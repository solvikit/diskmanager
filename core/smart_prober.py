"""core/smart_prober.py — Enhanced SMART probing with SAT/SCSI fallback.

Implements adaptive probing chain for various device types:
- auto detection
- SAT with different sector sizes (12, 16)
- SCSI devices
- USB bridges and controller quirks
- Partial SMART availability handling

Provides robust fallback chain and detailed diagnostics.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass
class ProbeResult:
    """Result of SMART probing attempt."""
    success: bool
    method: str
    device_path: str
    command: List[str]
    output: str
    error: Optional[str] = None
    execution_time_ms: float = 0.0
    partial_data: bool = False
    diagnostics: Dict[str, str] = field(default_factory=dict)
    
    def to_dict(self) -> Dict:
        """Convert to dictionary for storage."""
        return {
            'success': self.success,
            'method': self.method,
            'device_path': self.device_path,
            'command': self.command,
            'output': self.output,
            'error': self.error,
            'execution_time_ms': self.execution_time_ms,
            'partial_data': self.partial_data,
            'diagnostics': self.diagnostics
        }


class SmartProber:
    """Enhanced SMART prober with adaptive fallback chain."""
    
    # Known device types and their probing methods
    PROBE_METHODS = {
        'auto': ['smartctl', '-a', '-j'],
        'sat': ['smartctl', '-d', 'sat', '-a', '-j'],
        'sat12': ['smartctl', '-d', 'sat,12', '-a', '-j'],
        'sat16': ['smartctl', '-d', 'sat,16', '-a', '-j'],
        'scsi': ['smartctl', '-d', 'scsi', '-a', '-j'],
        'nvme': ['smartctl', '-d', 'nvme', '-a', '-j'],
        'usb': ['smartctl', '-d', 'usb', '-a', '-j'],
    }
    
    # Controller-specific quirks and workarounds
    CONTROLLER_QUIRKS = {
        'JMicron': {'method': 'sat', 'options': []},
        'ASMedia': {'method': 'sat12', 'options': []},
        'ODD': {'method': 'sat', 'options': []},
        'Vantec': {'method': 'scsi', 'options': []},
        'SunplusIT': {'method': 'sat16', 'options': []},
        'Initio': {'method': 'scsi', 'options': []},
        'ADATA': {'method': 'sat', 'options': []},
    }
    
    def __init__(self, timeout_s: int = 30):
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._probe_cache: Dict[str, ProbeResult] = {}
        self._controller_cache: Dict[str, str] = {}
        
    # ------------------------------------------------------------------
    # Main probing interface
    # ------------------------------------------------------------------
    
    def probe_device(self, device_path: str) -> ProbeResult:
        """Probe device with adaptive fallback chain."""
        # Check cache first
        with self._lock:
            if device_path in self._probe_cache:
                cached = self._probe_cache[device_path]
                # Cache is valid for 5 minutes
                if time.time() - cached.diagnostics.get('cache_time', 0) < 300:
                    return cached
        
        # Start with auto detection
        result = self._probe_with_method(device_path, 'auto')
        
        if not result.success:
            # Try device-specific fallbacks
            result = self._probe_device_specific_fallbacks(device_path)
        
        # Cache the result
        with self._lock:
            result.diagnostics['cache_time'] = time.time()
            self._probe_cache[device_path] = result
        
        return result
    
    def _probe_device_specific_fallbacks(self, device_path: str) -> ProbeResult:
        """Try device-specific fallback methods."""
        device_name = Path(device_path).name
        
        # Try to detect controller type
        controller = self._detect_controller_type(device_path)
        
        # Try controller-specific method
        if controller in self.CONTROLLER_QUIRKS:
            quirk = self.CONTROLLER_QUIRKS[controller]
            method = quirk['method']
            result = self._probe_with_method(device_path, method)
            if result.success:
                return result
        
        # Try generic fallbacks in order of preference
        fallback_order = ['sat', 'sat12', 'sat16', 'scsi', 'nvme', 'usb']
        
        for method in fallback_order:
            result = self._probe_with_method(device_path, method)
            if result.success or result.partial_data:
                return result
        
        # Return failure with diagnostics
        return ProbeResult(
            success=False,
            method='failed',
            device_path=device_path,
            command=[],
            output='',
            error='All probing methods failed',
            diagnostics={
                'attempted_methods': fallback_order,
                'controller_detected': controller,
                'device_name': device_name
            }
        )
    
    def _probe_with_method(self, device_path: str, method: str) -> ProbeResult:
        """Probe device with specific method."""
        if method not in self.PROBE_METHODS:
            return ProbeResult(
                success=False,
                method=method,
                device_path=device_path,
                command=[],
                output='',
                error=f'Unknown probing method: {method}',
                diagnostics={'error': 'unknown_method'}
            )
        
        command = self.PROBE_METHODS[method].copy()
        command.append(device_path)
        
        try:
            start_time = time.time()
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                check=False
            )
            execution_time = (time.time() - start_time) * 1000
            
            output = result.stdout.strip()
            error = result.stderr.strip() if result.stderr else None
            
            # Parse output to determine success
            success = self._is_smart_output_valid(output)
            partial_data = self._is_partial_smart_data(output)

            # Add diagnostics
            diagnostics = {
                'exit_code': result.returncode,
                'has_output': bool(output),
                'has_error': bool(error),
                'output_length': len(output),
                'partial_data': partial_data,
                'execution_time_ms': execution_time
            }
            
            # Try to parse JSON for more diagnostics
            if output:
                try:
                    json_data = json.loads(output)
                    if isinstance(json_data, dict):
                        diagnostics.update({
                            'json_format': True,
                            'smart_available': json_data.get('smart_status', {}).get('passed', False),
                            'model_name': json_data.get('model_name', 'Unknown'),
                            'serial_number': json_data.get('serial_number', 'Unknown')
                        })
                except json.JSONDecodeError:
                    diagnostics['json_format'] = False
                    diagnostics['smart_available'] = self._is_smart_output_valid(output)
            
            return ProbeResult(
                success=success,
                method=method,
                device_path=device_path,
                command=command,
                output=output,
                error=error,
                execution_time_ms=execution_time,
                partial_data=partial_data,
                diagnostics=diagnostics
            )
            
        except subprocess.TimeoutExpired:
            return ProbeResult(
                success=False,
                method=method,
                device_path=device_path,
                command=command,
                output='',
                error=f'Command timed out after {self.timeout_s}s',
                diagnostics={'timeout': True, 'timeout_s': self.timeout_s}
            )
        except Exception as e:
            return ProbeResult(
                success=False,
                method=method,
                device_path=device_path,
                command=command,
                output='',
                error=str(e),
                diagnostics={'exception': True, 'exception_type': type(e).__name__}
            )
    
    # ------------------------------------------------------------------
    # Helper methods
    # ------------------------------------------------------------------
    
    # Output fragments that indicate smartctl failed (shared by valid/partial checks)
    _FAILURE_INDICATORS = (
        'smartctl failed',
        'Device does not support SMART',
        'INQUIRY failed',
        'No SMART data available',
        'SMART status not supported',
    )

    # Fragments that prove the output carries real SMART data sections.
    # Includes SCSI and NVMe-only JSON keys: a SCSI drive answers with
    # scsi_*_log / temperature fields and no ata_smart_attributes at all.
    _SMART_DATA_INDICATORS = (
        'smart_status',
        'ata_smart_attributes',
        'nvme_smart_health_information_log',
        'scsi_error_counter_log',
        'scsi_grown_defect_list',
        'temperature',
        'power_on_time',
        'rotation_rate',
        'SMART Attributes Data Structure',
        'SMART overall-health self-assessment',
        'Device Model',
        'Serial Number',
    )

    def _is_smart_output_valid(self, output: str) -> bool:
        """Check if SMART output appears valid."""
        if not output:
            return False

        # Check for JSON format first: structured SMART fields outrank
        # any warning text that may accompany them in the payload.
        try:
            json_data = json.loads(output)
            if isinstance(json_data, dict):
                # Check for required SMART fields
                return 'smart_status' in json_data or 'ata_smart_attributes' in json_data
        except json.JSONDecodeError:
            pass

        # A failure marker disqualifies the output even if it also
        # contains benign words like 'smartctl'.
        if any(indicator in output for indicator in self._FAILURE_INDICATORS):
            return False

        # Check for text format indicators
        valid_indicators = [
            'SMART Attributes Data Structure',
            'SMART overall-health self-assessment',
            'smartctl',
            'Device Model',
            'Serial Number'
        ]

        return any(indicator in output for indicator in valid_indicators)
    
    def _is_partial_smart_data(self, output: str) -> bool:
        """Check if output contains partial SMART data."""
        if not output:
            return False

        matched = [i for i in self._FAILURE_INDICATORS if i in output]
        if not matched:
            return False

        # Partial only if the output carries recognizable SMART data
        # sections alongside the failure phrase — a bare error line with
        # trailing text must not stop the fallback chain early.
        return any(indicator in output for indicator in self._SMART_DATA_INDICATORS)
    
    def _detect_controller_type(self, device_path: str) -> str:
        """Detect controller type for device."""
        with self._lock:
            if device_path in self._controller_cache:
                return self._controller_cache[device_path]
        
        device_name = Path(device_path).name
        
        # Try to get USB information
        try:
            # Check if it's a USB device
            usb_path = f"/sys/block/{device_name}/device/../../../.."  # Go up to USB root
            if Path(usb_path).exists():
                # Look for vendor/product files
                for root_dir in [usb_path, f"/sys/block/{device_name}/device"]:
                    vendor_file = Path(root_dir) / "vendor"
                    product_file = Path(root_dir) / "product"
                    
                    vendor = None
                    product = None
                    
                    if vendor_file.exists():
                        with open(vendor_file, 'r') as f:
                            vendor = f.read().strip()
                    
                    if product_file.exists():
                        with open(product_file, 'r') as f:
                            product = f.read().strip()
                    
                    if vendor and product:
                        controller = f"{vendor}_{product}"
                        with self._lock:
                            self._controller_cache[device_path] = controller
                        return controller
        except Exception as _exc:
            logger.debug("_detect_controller_type: %s", _exc)
        
        # Try to get SCSI information
        try:
            scsi_path = f"/sys/block/{device_name}/device/scsi_device"
            if Path(scsi_path).exists():
                with open(scsi_path, 'r') as f:
                    scsi_info = f.read().strip()
                    if scsi_info:
                        with self._lock:
                            self._controller_cache[device_path] = f"scsi_{scsi_info}"
                        return f"scsi_{scsi_info}"
        except Exception as _exc:
            logger.debug("_detect_controller_type: %s", _exc)
        
        # Default to unknown
        with self._lock:
            self._controller_cache[device_path] = "unknown"
        return "unknown"
    
    # ------------------------------------------------------------------
    # Diagnostic methods
    # ------------------------------------------------------------------
    
    def get_probe_diagnostics(self, device_path: str) -> Dict:
        """Get comprehensive diagnostics for device probing."""
        diagnostics = {
            'device_path': device_path,
            'device_name': Path(device_path).name,
            'controller_type': self._detect_controller_type(device_path),
            'probe_history': []
        }
        
        # Get cached probe result
        with self._lock:
            if device_path in self._probe_cache:
                cached = self._probe_cache[device_path]
                diagnostics['last_probe'] = cached.to_dict()
                diagnostics['cache_age_s'] = time.time() - cached.diagnostics.get('cache_time', 0)
        
        # Test all probing methods
        for method in self.PROBE_METHODS.keys():
            result = self._probe_with_method(device_path, method)
            diagnostics['probe_history'].append({
                'method': method,
                'success': result.success,
                'partial_data': result.partial_data,
                'execution_time_ms': result.execution_time_ms,
                'error': result.error
            })
        
        return diagnostics
    
    def get_device_capabilities(self, device_path: str) -> Dict:
        """Get device capabilities and supported features."""
        capabilities = {
            'device_path': device_path,
            'smart_available': False,
            'smart_methods': [],
            'partial_smart': False,
            'controller_quirks': {},
            'recommended_method': None
        }
        
        # Test each method
        for method in self.PROBE_METHODS.keys():
            result = self._probe_with_method(device_path, method)
            
            if result.success:
                capabilities['smart_available'] = True
                capabilities['smart_methods'].append(method)
                
                # Set recommended method (prefer successful methods)
                if capabilities['recommended_method'] is None:
                    capabilities['recommended_method'] = method
            
            elif result.partial_data:
                capabilities['partial_smart'] = True
                capabilities['smart_methods'].append(method)
        
        # Add controller quirks
        controller = self._detect_controller_type(device_path)
        if controller in self.CONTROLLER_QUIRKS:
            capabilities['controller_quirks'] = self.CONTROLLER_QUIRKS[controller]
        
        return capabilities
    
    def clear_cache(self, device_path: Optional[str] = None) -> None:
        """Clear probing cache."""
        with self._lock:
            if device_path:
                self._probe_cache.pop(device_path, None)
                self._controller_cache.pop(device_path, None)
            else:
                self._probe_cache.clear()
                self._controller_cache.clear()
    
    # ------------------------------------------------------------------
    # Batch operations
    # ------------------------------------------------------------------
    
    def probe_multiple_devices(self, device_paths: List[str]) -> Dict[str, ProbeResult]:
        """Probe multiple devices efficiently."""
        results = {}
        
        for device_path in device_paths:
            results[device_path] = self.probe_device(device_path)
        
        return results
    
    def get_fleet_summary(self) -> Dict:
        """Get summary of all probed devices."""
        with self._lock:
            summary = {
                'total_devices': len(self._probe_cache),
                'successful_probes': 0,
                'failed_probes': 0,
                'partial_probes': 0,
                'method_distribution': {},
                'controller_distribution': {},
                'average_execution_time_ms': 0.0
            }
            
            execution_times = []
            
            for device_path, result in self._probe_cache.items():
                if result.success:
                    summary['successful_probes'] += 1
                elif result.partial_data:
                    summary['partial_probes'] += 1
                else:
                    summary['failed_probes'] += 1
                
                # Count methods
                method = result.method
                summary['method_distribution'][method] = summary['method_distribution'].get(method, 0) + 1
                
                # Count controllers
                controller = result.diagnostics.get('controller_detected', 'unknown')
                summary['controller_distribution'][controller] = summary['controller_distribution'].get(controller, 0) + 1
                
                execution_times.append(result.execution_time_ms)
            
            if execution_times:
                summary['average_execution_time_ms'] = sum(execution_times) / len(execution_times)
        
        return summary


# Global prober instance
_global_prober: Optional[SmartProber] = None
_prober_lock = threading.Lock()


def get_global_prober() -> Optional[SmartProber]:
    """Get the global SMART prober instance."""
    with _prober_lock:
        return _global_prober


def initialize_global_prober(timeout_s: int = 30) -> SmartProber:
    """Initialize the global SMART prober."""
    with _prober_lock:
        global _global_prober
        _global_prober = SmartProber(timeout_s=timeout_s)
        return _global_prober
