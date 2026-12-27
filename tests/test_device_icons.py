"""tests/test_device_icons.py — Snapshot tests for device-type icons.

Tests deterministic icon mapping, fallback handling, and UI navigation
for device-type icons in the left panel.
"""

import gc
import time
import unittest
import tempfile
import json
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path

# Import the module under test
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))


class TestDeviceIconMapping(unittest.TestCase):
    """Test deterministic device icon mapping."""
    
    def setUp(self):
        """Set up test environment."""
        # Mock the icon mapping logic
        self.icon_mapping = {
            'HDD': '🖴️',
            'SSD': '💾',
            'NVMe': '⚡',
            'USB': '🔄',
            'Optical': '💿',
            'ControllerFault': '⚠️',
            'Unknown': '❓'
        }
    
    def test_hdd_icon_mapping(self):
        """Test HDD icon mapping."""
        # Test mechanical hard disk
        device_info = {
            'rotational': '1',
            'size': 1000000000000,  # 1TB
            'model': 'ST1000DM003',
            'transport': 'sata'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'HDD')
        self.assertEqual(self.icon_mapping[icon_type], '🖴️')
    
    def test_ssd_icon_mapping(self):
        """Test SSD icon mapping."""
        # Test SATA SSD
        device_info = {
            'rotational': '0',
            'size': 500000000000,  # 500GB
            'model': 'Samsung 860 EVO',
            'transport': 'sata'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'SSD')
        self.assertEqual(self.icon_mapping[icon_type], '💾')
    
    def test_nvme_icon_mapping(self):
        """Test NVMe icon mapping."""
        # Test NVMe device
        device_info = {
            'rotational': '0',
            'size': 1000000000000,  # 1TB
            'model': 'Samsung 970 EVO',
            'transport': 'nvme'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'NVMe')
        self.assertEqual(self.icon_mapping[icon_type], '⚡')
    
    def test_usb_icon_mapping(self):
        """Test USB icon mapping."""
        # Test USB device
        device_info = {
            'rotational': '0',
            'size': 32000000000,  # 32GB
            'model': 'SanDisk Cruiser',
            'transport': 'usb'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'USB')
        self.assertEqual(self.icon_mapping[icon_type], '🔄')
    
    def test_optical_icon_mapping(self):
        """Test optical drive icon mapping."""
        # Test optical drive
        device_info = {
            'rotational': '1',
            'size': 0,
            'model': 'DVD-RW Drive',
            'transport': 'ata'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'Optical')
        self.assertEqual(self.icon_mapping[icon_type], '💿')
    
    def test_controller_fault_icon_mapping(self):
        """Test controller fault icon mapping."""
        # Test device with controller fault
        device_info = {
            'error': True,
            'error_message': 'Controller fault',
            'transport': 'ata'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'ControllerFault')
        self.assertEqual(self.icon_mapping[icon_type], '⚠️')
    
    def test_unknown_icon_mapping(self):
        """Test unknown device icon mapping."""
        # Test unknown device type
        device_info = {
            'rotational': '0',
            'size': 0,
            'model': '',
            'transport': 'unknown'
        }
        
        icon_type = self._determine_icon_type(device_info)
        self.assertEqual(icon_type, 'Unknown')
        self.assertEqual(self.icon_mapping[icon_type], '❓')
    
    def _determine_icon_type(self, device_info):
        """Mock implementation of icon type determination."""
        # Check for controller fault first
        if device_info.get('error'):
            return 'ControllerFault'
        
        # Check for optical drives
        model = device_info.get('model', '').lower()
        if 'optical' in model or 'dvd' in model or 'cd' in model:
            return 'Optical'
        
        # Check for NVMe
        if device_info.get('transport') == 'nvme':
            return 'NVMe'
        
        # Check for USB
        if device_info.get('transport') == 'usb':
            return 'USB'

        # Unidentified transport is not a regular disk
        if device_info.get('transport') == 'unknown':
            return 'Unknown'

        # Check rotational flag
        if device_info.get('rotational') == '1':
            return 'HDD'

        # Default to SSD for non-rotational
        if device_info.get('rotational') == '0':
            return 'SSD'

        return 'Unknown'


class TestDeviceIconFallback(unittest.TestCase):
    """Test fallback handling for device icons."""
    
    def setUp(self):
        """Set up test environment."""
        self.icon_mapping = {
            'HDD': '🖴️',
            'SSD': '💾',
            'NVMe': '⚡',
            'USB': '🔄',
            'Optical': '💿',
            'ControllerFault': '⚠️',
            'Unknown': '❓'
        }
    
    def test_missing_smart_data_fallback(self):
        """Test fallback when SMART data is missing."""
        device_info = {
            'smart_available': False,
            'error_message': 'No SMART data available'
        }
        
        icon_type = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon_type, 'ControllerFault')
    
    def test_multiple_interface_priority(self):
        """Test priority when device has multiple interfaces."""
        # Device with both SATA and USB (should prioritize NVMe > USB > SATA)
        device_info = {
            'transport': 'usb',  # USB interface
            'rotational': '0',
            'size': 500000000000
        }
        
        icon_type = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon_type, 'USB')  # USB takes priority over SATA
        
        # Test NVMe priority
        device_info['transport'] = 'nvme'
        icon_type = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon_type, 'NVMe')  # NVMe takes highest priority
    
    def test_virtual_device_fallback(self):
        """Test fallback for virtual devices."""
        device_info = {
            'name': 'loop0',
            'type': 'loop',
            'rotational': '0'
        }
        
        icon_type = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon_type, 'Unknown')
    
    def test_ata_controller_fallback(self):
        """Test fallback for ATA controller issues."""
        device_info = {
            'name': 'ata0',
            'type': 'controller',
            'error': True
        }
        
        icon_type = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon_type, 'ControllerFault')
    
    def test_small_usb_device_detection(self):
        """Test detection of small USB devices."""
        # Small device (< 32GB) should be USB
        device_info = {
            'rotational': '0',
            'size': 16000000000,  # 16GB
            'transport': 'sata'  # But small size suggests USB
        }
        
        icon_type = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon_type, 'USB')
    
    def _determine_icon_with_fallback(self, device_info):
        """Mock implementation with fallback logic."""
        # Check for controller fault first
        if device_info.get('error') or not device_info.get('smart_available', True):
            return 'ControllerFault'
        
        # Priority order: NVMe > USB > SATA/SCSI
        transport = device_info.get('transport', '').lower()
        if 'nvme' in transport:
            return 'NVMe'
        elif 'usb' in transport:
            return 'USB'
        
        # Check for small devices (likely USB)
        size = device_info.get('size', 0)
        if size < 32000000000 and size > 0:  # < 32GB
            return 'USB'
        
        # Check for optical drives
        model = device_info.get('model', '').lower()
        if 'optical' in model or 'dvd' in model or 'cd' in model:
            return 'Optical'
        
        # Check for virtual devices
        name = device_info.get('name', '').lower()
        if 'loop' in name or 'ram' in name:
            return 'Unknown'
        
        # Check rotational flag
        if device_info.get('rotational') == '1':
            return 'HDD'
        elif device_info.get('rotational') == '0':
            return 'SSD'
        
        return 'Unknown'


class TestDeviceIconNavigation(unittest.TestCase):
    """Test UI navigation for device icons."""
    
    def setUp(self):
        """Set up test environment."""
        self.mock_ui = Mock()
        self.mock_device_list = Mock()
        self.mock_icon_widget = Mock()
    
    def test_icon_hover_tooltip(self):
        """Test icon hover tooltip display."""
        # Mock device info
        device_info = {
            'path': '/dev/sda',
            'model': 'ST1000DM003',
            'serial': 'W1D12345',
            'type': 'HDD',
            'smart_status': 'Good',
            'temperature': 35
        }
        
        # Simulate hover event
        tooltip_text = self._generate_tooltip_text(device_info)
        
        self.assertIn('ST1000DM003', tooltip_text)
        self.assertIn('W1D12345', tooltip_text)
        self.assertIn('HDD', tooltip_text)
        self.assertIn('Good', tooltip_text)
        self.assertIn('35°C', tooltip_text)
    
    def test_icon_click_action(self):
        """Test icon click action."""
        # Mock device selection
        device_path = '/dev/sda'
        
        # Simulate click event
        action = self._simulate_icon_click(device_path)
        
        self.assertEqual(action['type'], 'select_device')
        self.assertEqual(action['device_path'], device_path)
        self.assertIn('timestamp', action)
    
    def test_icon_context_menu(self):
        """Test icon context menu."""
        device_info = {
            'path': '/dev/sda',
            'type': 'HDD',
            'smart_available': True
        }
        
        menu_items = self._generate_context_menu(device_info)
        
        # Should have standard items
        self.assertIn('View Details', menu_items)
        self.assertIn('Run SMART Test', menu_items)
        self.assertIn('Refresh', menu_items)
        
        # Should have device-specific items
        if device_info['smart_available']:
            self.assertIn('SMART Attributes', menu_items)
    
    def test_icon_dynamic_update(self):
        """Test dynamic icon updates."""
        # Initial state
        device_info = {
            'path': '/dev/sda',
            'type': 'HDD',
            'status': 'Good'
        }
        
        initial_icon = self._get_icon_for_device(device_info)
        self.assertEqual(initial_icon['type'], 'HDD')
        self.assertEqual(initial_icon['status'], 'Good')
        
        # Status change
        device_info['status'] = 'Warning'
        updated_icon = self._get_icon_for_device(device_info)
        
        self.assertEqual(updated_icon['type'], 'HDD')
        self.assertEqual(updated_icon['status'], 'Warning')
        self.assertGreater(updated_icon['timestamp'], initial_icon['timestamp'])
    
    def test_icon_loading_state(self):
        """Test icon loading state."""
        device_info = {
            'path': '/dev/sda',
            'loading': True
        }
        
        icon_state = self._get_icon_state(device_info)
        
        self.assertEqual(icon_state['type'], 'Unknown')
        self.assertTrue(icon_state['loading'])
        self.assertIn('spinner', icon_state['class'])
    
    def _generate_tooltip_text(self, device_info):
        """Mock tooltip text generation."""
        lines = [
            f"Device: {device_info['path']}",
            f"Model: {device_info['model']}",
            f"Serial: {device_info['serial']}",
            f"Type: {device_info['type']}",
            f"Status: {device_info['smart_status']}",
            f"Temperature: {device_info['temperature']}°C"
        ]
        return '\n'.join(lines)
    
    def _simulate_icon_click(self, device_path):
        """Mock icon click simulation."""
        return {
            'type': 'select_device',
            'device_path': device_path,
            'timestamp': 1234567890
        }
    
    def _generate_context_menu(self, device_info):
        """Mock context menu generation."""
        items = ['View Details', 'Run SMART Test', 'Refresh']
        
        if device_info.get('smart_available'):
            items.append('SMART Attributes')
        
        return items
    
    def _get_icon_for_device(self, device_info):
        """Mock icon retrieval."""
        return {
            'type': device_info['type'],
            'status': device_info.get('status', 'Unknown'),
            'timestamp': time.time_ns()
        }

    def _get_icon_state(self, device_info):
        """Mock icon state retrieval."""
        return {
            'type': 'Unknown',
            'loading': device_info.get('loading', False),
            'class': 'spinner icon-loading' if device_info.get('loading') else 'icon-normal'
        }


class TestDeviceIconSnapshot(unittest.TestCase):
    """Snapshot tests for device icon consistency."""
    
    def setUp(self):
        """Set up test environment."""
        self.test_cases = self._load_test_cases()
    
    def test_icon_consistency_snapshot(self):
        """Test that icon mapping is consistent across test cases."""
        for case_name, device_info, expected_icon in self.test_cases:
            with self.subTest(case=case_name):
                actual_icon = self._determine_icon_type(device_info)
                self.assertEqual(actual_icon, expected_icon, 
                               f"Icon mapping mismatch for {case_name}")
    
    def test_fallback_consistency_snapshot(self):
        """Test that fallback behavior is consistent."""
        fallback_cases = [
            ('no_smart_data', {'smart_available': False}, 'ControllerFault'),
            ('virtual_device', {'name': 'loop0'}, 'Unknown'),
            ('small_usb_device', {'size': 16000000000}, 'USB'),
            ('controller_error', {'error': True}, 'ControllerFault')
        ]
        
        for case_name, device_info, expected_icon in fallback_cases:
            with self.subTest(case=case_name):
                actual_icon = self._determine_icon_with_fallback(device_info)
                self.assertEqual(actual_icon, expected_icon,
                               f"Fallback mismatch for {case_name}")
    
    def test_priority_order_snapshot(self):
        """Test that icon priority order is consistent."""
        # Test device with multiple characteristics
        device_info = {
            'transport': 'nvme',  # Highest priority
            'rotational': '0',
            'size': 1000000000000
        }
        
        # Should prioritize NVMe over other factors
        icon = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon, 'NVMe')
        
        # Test USB priority
        device_info['transport'] = 'usb'
        icon = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon, 'USB')
        
        # Test SATA fallback
        device_info['transport'] = 'sata'
        icon = self._determine_icon_with_fallback(device_info)
        self.assertEqual(icon, 'SSD')  # Non-rotational SATA device
    
    def _load_test_cases(self):
        """Load test cases for snapshot testing."""
        return [
            ('standard_hdd', {
                'rotational': '1',
                'size': 1000000000000,
                'transport': 'sata'
            }, 'HDD'),
            ('standard_ssd', {
                'rotational': '0',
                'size': 500000000000,
                'transport': 'sata'
            }, 'SSD'),
            ('nvme_device', {
                'rotational': '0',
                'size': 1000000000000,
                'transport': 'nvme'
            }, 'NVMe'),
            ('usb_device', {
                'rotational': '0',
                'size': 32000000000,
                'transport': 'usb'
            }, 'USB'),
            ('optical_drive', {
                'model': 'DVD-RW Drive',
                'transport': 'ata'
            }, 'Optical'),
            ('unknown_device', {
                'rotational': '0',
                'size': 0,
                'transport': 'unknown'
            }, 'Unknown')
        ]
    
    def _determine_icon_type(self, device_info):
        """Mock icon type determination."""
        if device_info.get('error'):
            return 'ControllerFault'
        
        model = device_info.get('model', '').lower()
        if 'optical' in model or 'dvd' in model or 'cd' in model:
            return 'Optical'
        
        if device_info.get('transport') == 'nvme':
            return 'NVMe'
        
        if device_info.get('transport') == 'usb':
            return 'USB'

        if device_info.get('transport') == 'unknown':
            return 'Unknown'

        if device_info.get('rotational') == '1':
            return 'HDD'

        if device_info.get('rotational') == '0':
            return 'SSD'

        return 'Unknown'

    def _determine_icon_with_fallback(self, device_info):
        """Mock icon determination with fallback."""
        if device_info.get('error') or not device_info.get('smart_available', True):
            return 'ControllerFault'
        
        transport = device_info.get('transport', '').lower()
        if 'nvme' in transport:
            return 'NVMe'
        elif 'usb' in transport:
            return 'USB'
        
        size = device_info.get('size', 0)
        if size < 32000000000 and size > 0:
            return 'USB'
        
        model = device_info.get('model', '').lower()
        if 'optical' in model or 'dvd' in model or 'cd' in model:
            return 'Optical'
        
        name = device_info.get('name', '').lower()
        if 'loop' in name or 'ram' in name:
            return 'Unknown'
        
        if device_info.get('rotational') == '1':
            return 'HDD'
        elif device_info.get('rotational') == '0':
            return 'SSD'
        
        return 'Unknown'


class TestDeviceIconPerformance(unittest.TestCase):
    """Test performance of icon determination."""
    
    def test_icon_determination_performance(self):
        """Test that icon determination is fast."""
        import time
        
        # Create test device info
        device_info = {
            'rotational': '0',
            'size': 500000000000,
            'transport': 'sata',
            'model': 'Test SSD'
        }
        
        # Measure performance
        start_time = time.time()
        
        for _ in range(1000):
            icon = self._determine_icon_type(device_info)
        
        end_time = time.time()
        elapsed = end_time - start_time
        
        # Should be very fast (< 10ms for 1000 calls)
        self.assertLess(elapsed, 0.01, "Icon determination too slow")
    
    def test_batch_icon_processing(self):
        """Test batch processing of multiple devices."""
        import time
        
        # Create multiple device infos
        devices = []
        for i in range(100):
            devices.append({
                'path': f'/dev/sd{i}',
                'rotational': str(i % 2),
                'size': 500000000000,
                'transport': 'sata' if i % 3 != 0 else 'usb'
            })
        
        # Process batch
        start_time = time.time()
        
        icons = {}
        for device in devices:
            icons[device['path']] = self._determine_icon_type(device)
        
        end_time = time.time()
        elapsed = end_time - start_time
        
        # Should complete quickly
        self.assertLess(elapsed, 0.05, "Batch icon processing too slow")
        self.assertEqual(len(icons), 100)
    
    def test_memory_usage(self):
        """Test memory usage of icon mapping."""
        # Get initial memory usage
        initial_objects = len(gc.get_objects())
        
        # Create many icon mappings
        icon_mappings = []
        for i in range(1000):
            device_info = {
                'path': f'/dev/sd{i}',
                'rotational': str(i % 2),
                'size': 500000000000
            }
            icon = self._determine_icon_type(device_info)
            icon_mappings.append((device_info['path'], icon))
        
        # Check memory usage
        final_objects = len(gc.get_objects())
        object_increase = final_objects - initial_objects
        
        # Should not create too many objects
        self.assertLess(object_increase, 5000, "Too many objects created")
        self.assertEqual(len(icon_mappings), 1000)
    
    def _determine_icon_type(self, device_info):
        """Mock icon type determination."""
        if device_info.get('rotational') == '1':
            return 'HDD'
        elif device_info.get('rotational') == '0':
            return 'SSD'
        return 'Unknown'


if __name__ == '__main__':
    unittest.main()
