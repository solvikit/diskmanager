"""tests/test_smart_prober.py — Unit tests for SmartProber SAT/SCSI fallback.

Tests adaptive probing chain, controller quirks, fallback methods,
and comprehensive diagnostics for USB bridges and controller issues.
"""

import json
import unittest
import tempfile
import time
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path
import subprocess

# Import the module under test
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.smart_prober import (
    SmartProber, 
    ProbeResult, 
    initialize_global_prober,
    get_global_prober
)


class TestSmartProber(unittest.TestCase):
    """Test cases for SmartProber SAT/SCSI fallback."""
    
    def setUp(self):
        """Set up test environment."""
        self.prober = SmartProber(timeout_s=5)
        self.test_device = "/dev/sda"
    
    def tearDown(self):
        """Clean up test environment."""
        self.prober.clear_cache()
    
    @patch('subprocess.run')
    def test_auto_probe_success(self, mock_run):
        """Test successful auto probing."""
        # Mock successful smartctl output
        mock_result = Mock()
        mock_result.stdout = '{"smart_status": {"passed": true}, "model_name": "TestDisk"}'
        mock_result.stderr = ""
        mock_result.returncode = 0
        mock_run.return_value = mock_result
        
        # Probe device
        result = self.prober.probe_device(self.test_device)
        
        self.assertTrue(result.success)
        self.assertEqual(result.method, 'auto')
        self.assertEqual(result.device_path, self.test_device)
        self.assertIn('smartctl', result.command)
        self.assertIn('-a', result.command)
        self.assertIn('-j', result.command)
        self.assertIn(self.test_device, result.command)
    
    @patch('subprocess.run')
    def test_auto_probe_fallback_to_sat(self, mock_run):
        """Test fallback from auto to SAT method."""
        # Mock auto failure
        mock_auto = Mock()
        mock_auto.stdout = ""
        mock_auto.stderr = "Device does not support SMART"
        mock_auto.returncode = 1
        mock_auto.side_effect = subprocess.TimeoutExpired("smartctl", 5)
        
        # Mock SAT success
        mock_sat = Mock()
        mock_sat.stdout = '{"smart_status": {"passed": true}, "model_name": "SATDisk"}'
        mock_sat.stderr = ""
        mock_sat.returncode = 0
        
        # Configure mock to return different results based on command
        def side_effect(cmd, **kwargs):
            if 'sat' in cmd:
                return mock_sat
            else:
                raise subprocess.TimeoutExpired("smartctl", 5)

        mock_run.side_effect = side_effect

        # Probe device
        result = self.prober.probe_device(self.test_device)

        # Should eventually succeed with SAT method
        self.assertTrue(result.success)
        self.assertEqual(result.method, 'sat')
        self.assertIn('-d', result.command)
        self.assertIn('sat', result.command)
    
    @patch('subprocess.run')
    def test_sat12_fallback(self, mock_run):
        """Test SAT12 fallback method."""
        # Mock SAT12 success
        mock_result = Mock()
        mock_result.stdout = '{"smart_status": {"passed": true}, "model_name": "SAT12Disk"}'
        mock_result.stderr = ""
        mock_result.returncode = 0
        mock_run.return_value = mock_result
        
        # Probe with SAT12 method directly
        result = self.prober._probe_with_method(self.test_device, 'sat12')
        
        self.assertTrue(result.success)
        self.assertEqual(result.method, 'sat12')
        self.assertIn('-d', result.command)
        self.assertIn('sat,12', result.command)
    
    @patch('subprocess.run')
    def test_scsi_probe(self, mock_run):
        """Test SCSI probing method."""
        # Mock SCSI success
        mock_result = Mock()
        mock_result.stdout = '{"smart_status": {"passed": true}, "model_name": "SCSIDisk"}'
        mock_result.stderr = ""
        mock_result.returncode = 0
        mock_run.return_value = mock_result
        
        # Probe with SCSI method
        result = self.prober._probe_with_method(self.test_device, 'scsi')
        
        self.assertTrue(result.success)
        self.assertEqual(result.method, 'scsi')
        self.assertIn('-d', result.command)
        self.assertIn('scsi', result.command)
    
    @patch('subprocess.run')
    def test_partial_smart_data(self, mock_run):
        """Test handling of partial SMART data."""
        # Mock partial SMART output: failure marker + real SMART sections
        mock_result = Mock()
        mock_result.stdout = (
            "smartctl failed: error reading log\n"
            "Device Model: TestDisk\n"
            "Serial Number: ABC123"
        )
        mock_result.stderr = "Device does not support SMART"
        mock_result.returncode = 1
        mock_run.return_value = mock_result
        
        # Probe device
        result = self.prober._probe_with_method(self.test_device, 'auto')
        
        self.assertFalse(result.success)
        self.assertTrue(result.partial_data)
        self.assertIn('partial_data', result.diagnostics)

    @patch('subprocess.run')
    def test_partial_scsi_smart_data(self, mock_run):
        """SCSI JSON payload + warning text must still count as partial data."""
        mock_result = Mock()
        mock_result.stdout = json.dumps({
            "scsi_error_counter_log": {"read": {"total_errors_corrected": 3}},
            "temperature": {"current": 38},
            "smartctl": {"messages": [{"string": "SMART status not supported"}]},
        })
        mock_result.stderr = ""
        mock_result.returncode = 4
        mock_run.return_value = mock_result

        result = self.prober._probe_with_method(self.test_device, 'scsi')

        self.assertFalse(result.success)
        self.assertTrue(result.partial_data)

    @patch('subprocess.run')
    def test_bare_failure_text_is_not_partial(self, mock_run):
        """A bare failure line must not stop the fallback chain as partial."""
        mock_result = Mock()
        mock_result.stdout = "INQUIRY failed: unsupported field"
        mock_result.stderr = ""
        mock_result.returncode = 1
        mock_run.return_value = mock_result

        result = self.prober._probe_with_method(self.test_device, 'auto')

        self.assertFalse(result.success)
        self.assertFalse(result.partial_data)
    
    @patch('subprocess.run')
    def test_timeout_handling(self, mock_run):
        """Test timeout handling."""
        # Mock timeout
        mock_run.side_effect = subprocess.TimeoutExpired("smartctl", 5)
        
        # Probe device
        result = self.prober._probe_with_method(self.test_device, 'auto')
        
        self.assertFalse(result.success)
        self.assertIn('timed out', result.error.lower())
        self.assertTrue(result.diagnostics.get('timeout'))
    
    def test_probe_diagnostics(self):
        """Test comprehensive probe diagnostics."""
        # Mock all probing methods to fail
        with patch.object(self.prober, '_probe_with_method') as mock_probe:
            mock_probe.return_value = ProbeResult(
                success=False,
                method='test',
                device_path=self.test_device,
                command=['test'],
                output='',
                error='Test failure'
            )
            
            # Get diagnostics
            diagnostics = self.prober.get_probe_diagnostics(self.test_device)
            
            self.assertIn('device_path', diagnostics)
            self.assertIn('device_name', diagnostics)
            self.assertIn('controller_type', diagnostics)
            self.assertIn('probe_history', diagnostics)
            self.assertEqual(len(diagnostics['probe_history']), len(self.prober.PROBE_METHODS))
    
    def test_device_capabilities(self):
        """Test device capabilities detection."""
        # Mock successful probing for some methods
        with patch.object(self.prober, '_probe_with_method') as mock_probe:
            def side_effect(device_path, method):
                return ProbeResult(
                    success=method in ['auto', 'sat'],
                    method=method,
                    device_path=device_path,
                    command=['smartctl', '-d', method, '-a', '-j', device_path],
                    output='{"smart_status": {"passed": true}}',
                    error=None
                )
            
            mock_probe.side_effect = side_effect
            
            # Get capabilities
            capabilities = self.prober.get_device_capabilities(self.test_device)
            
            self.assertTrue(capabilities['smart_available'])
            self.assertIn('auto', capabilities['smart_methods'])
            self.assertIn('sat', capabilities['smart_methods'])
            self.assertEqual(capabilities['recommended_method'], 'auto')
    
    def test_controller_quirks(self):
        """Test controller-specific quirks."""
        # Test known controller quirks
        self.assertIn('JMicron', self.prober.CONTROLLER_QUIRKS)
        self.assertIn('ASMedia', self.prober.CONTROLLER_QUIRKS)
        self.assertIn('ODD', self.prober.CONTROLLER_QUIRKS)
        
        # Check quirk structure
        jmicron_quirk = self.prober.CONTROLLER_QUIRKS['JMicron']
        self.assertIn('method', jmicron_quirk)
        self.assertIn('options', jmicron_quirk)
        self.assertEqual(jmicron_quirk['method'], 'sat')
    
    @patch('subprocess.run')
    @patch('builtins.open', create=True)
    @patch('pathlib.Path.exists')
    def test_controller_detection(self, mock_exists, mock_open, mock_run):
        """Test controller type detection."""
        # Mock USB device detection
        mock_exists.return_value = True
        mock_file = Mock()
        mock_file.read.return_value = "0x058f\n0x6387\n"  # Alcor Micro
        mock_open.return_value.__enter__.return_value = mock_file
        
        # Detect controller
        controller = self.prober._detect_controller_type(self.test_device)
        
        self.assertIsInstance(controller, str)
        self.assertIn(controller, self.prober._controller_cache.values())
        self.assertEqual(self.prober._controller_cache.get(self.test_device), controller)
    
    def test_cache_functionality(self):
        """Test probe result caching."""
        # Mock successful probe
        with patch.object(self.prober, '_probe_with_method') as mock_probe:
            mock_probe.return_value = ProbeResult(
                success=True,
                method='auto',
                device_path=self.test_device,
                command=['test'],
                output='{"smart_status": {"passed": true}}',
                error=None
            )
            
            # First probe should call the method
            result1 = self.prober.probe_device(self.test_device)
            self.assertEqual(mock_probe.call_count, 1)
            
            # Second probe should use cache
            result2 = self.prober.probe_device(self.test_device)
            self.assertEqual(mock_probe.call_count, 1)  # No additional calls
            
            # Results should be identical
            self.assertEqual(result1.success, result2.success)
            self.assertEqual(result1.method, result2.method)
    
    def test_clear_cache(self):
        """Test cache clearing."""
        # Add something to cache
        with patch.object(self.prober, '_probe_with_method') as mock_probe:
            mock_probe.return_value = ProbeResult(
                success=True,
                method='auto',
                device_path=self.test_device,
                command=['test'],
                output='{"smart_status": {"passed": true}}',
                error=None
            )
            
            # Probe to populate cache
            self.prober.probe_device(self.test_device)
            self.assertIn(self.test_device, self.prober._probe_cache)
            
            # Clear cache
            self.prober.clear_cache(self.test_device)
            self.assertNotIn(self.test_device, self.prober._probe_cache)
            
            # Clear all cache
            self.prober.clear_cache()
            self.assertEqual(len(self.prober._probe_cache), 0)
    
    def test_fleet_summary(self):
        """Test fleet summary statistics."""
        # Add some devices to cache
        devices = ["/dev/sda", "/dev/sdb", "/dev/sdc"]
        
        with patch.object(self.prober, '_probe_with_method') as mock_probe:
            def side_effect(device_path, method):
                return ProbeResult(
                    success=device_path != "/dev/sdc",  # One fails
                    method='auto',
                    device_path=device_path,
                    command=['test'],
                    output='{"smart_status": {"passed": true}}',
                    error=None if device_path != "/dev/sdc" else "Failed",
                    execution_time_ms=100 + hash(device_path) % 50
                )
            
            mock_probe.side_effect = side_effect
            
            # Probe all devices
            for device in devices:
                self.prober.probe_device(device)
            
            # Get fleet summary
            summary = self.prober.get_fleet_summary()
            
            self.assertEqual(summary['total_devices'], 3)
            self.assertEqual(summary['successful_probes'], 2)
            self.assertEqual(summary['failed_probes'], 1)
            self.assertIn('method_distribution', summary)
            self.assertIn('controller_distribution', summary)
            self.assertGreater(summary['average_execution_time_ms'], 0)
    
    def test_multiple_devices(self):
        """Test probing multiple devices."""
        devices = ["/dev/sda", "/dev/sdb", "/dev/sdc"]
        
        with patch.object(self.prober, '_probe_with_method') as mock_probe:
            def side_effect(device_path, method):
                return ProbeResult(
                    success=True,
                    method='auto',
                    device_path=device_path,
                    command=['test'],
                    output='{"smart_status": {"passed": true}}',
                    error=None
                )

            mock_probe.side_effect = side_effect

            # Probe multiple devices
            results = self.prober.probe_multiple_devices(devices)
            
            self.assertEqual(len(results), 3)
            self.assertIn('/dev/sda', results)
            self.assertIn('/dev/sdb', results)
            self.assertIn('/dev/sdc', results)
            
            # All should be successful
            for device, result in results.items():
                self.assertTrue(result.success)
                self.assertEqual(result.device_path, device)
    
    def test_global_smart_prober(self):
        """Test global smart prober initialization and access."""
        # Initialize global prober
        global_prober = initialize_global_prober(timeout_s=15)
        
        self.assertIsNotNone(global_prober)
        self.assertEqual(global_prober.timeout_s, 15)
        
        # Access global prober
        accessed_prober = get_global_prober()
        self.assertIs(global_prober, accessed_prober)


class TestSmartProberEdgeCases(unittest.TestCase):
    """Test edge cases and error handling."""
    
    def setUp(self):
        """Set up test environment."""
        self.prober = SmartProber(timeout_s=1)  # Short timeout for testing
        self.test_device = "/dev/nonexistent"
    
    def test_unknown_probing_method(self):
        """Test handling of unknown probing method."""
        result = self.prober._probe_with_method(self.test_device, 'unknown_method')
        
        self.assertFalse(result.success)
        self.assertEqual(result.method, 'unknown_method')
        self.assertIn('unknown probing method', result.error.lower())
    
    def test_empty_device_path(self):
        """Test handling of empty device path."""
        result = self.prober._probe_with_method('', 'auto')
        
        self.assertFalse(result.success)
        self.assertEqual(result.device_path, '')
    
    def test_subprocess_exception(self):
        """Test handling of subprocess exceptions."""
        with patch('subprocess.run') as mock_run:
            mock_run.side_effect = OSError("Permission denied")
            
            result = self.prober._probe_with_method(self.test_device, 'auto')
            
            self.assertFalse(result.success)
            self.assertIn('permission denied', result.error.lower())
            self.assertTrue(result.diagnostics.get('exception'))
    
    def test_malformed_json_output(self):
        """Test handling of malformed JSON output."""
        with patch('subprocess.run') as mock_run:
            mock_result = Mock()
            mock_result.stdout = '{"invalid": json}'  # Missing closing brace
            mock_result.stderr = ""
            mock_result.returncode = 0
            mock_run.return_value = mock_result
            
            result = self.prober._probe_with_method(self.test_device, 'auto')

            # Malformed JSON without required SMART fields is not valid output
            self.assertFalse(result.success)
            self.assertFalse(result.diagnostics.get('json_format'))
    
    def test_no_smart_data_available(self):
        """Test handling when no SMART data is available."""
        with patch('subprocess.run') as mock_run:
            mock_result = Mock()
            mock_result.stdout = "Device does not support SMART"
            mock_result.stderr = ""
            mock_result.returncode = 1
            mock_run.return_value = mock_result
            
            result = self.prober._probe_with_method(self.test_device, 'auto')
            
            self.assertFalse(result.success)
            self.assertFalse(result.partial_data)
    
    def test_execution_time_measurement(self):
        """Test execution time measurement."""
        with patch('subprocess.run') as mock_run:
            mock_result = Mock()
            mock_result.stdout = '{"smart_status": {"passed": true}}'
            mock_result.stderr = ""
            mock_result.returncode = 0
            mock_run.return_value = mock_result
            
            result = self.prober._probe_with_method(self.test_device, 'auto')
            
            self.assertGreater(result.execution_time_ms, 0)
            self.assertIn('execution_time_ms', result.diagnostics)


if __name__ == '__main__':
    unittest.main()
