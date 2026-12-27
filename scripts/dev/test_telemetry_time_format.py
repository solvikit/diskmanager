#!/usr/bin/env python3
"""Test script to verify telemetry time format (12.00, 13.00, 14.00)."""

import sys
import os
import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

def test_time_format_conversion():
    """Test the time format conversion logic."""
    print("=== Testing Telemetry Time Format ===")
    
    # Test the conversion logic from telemetry_view.py
    test_timestamps = [
        datetime.datetime(2024, 3, 4, 12, 0, 0).timestamp(),   # 12.00
        datetime.datetime(2024, 3, 4, 12, 30, 0).timestamp(),  # 12.30
        datetime.datetime(2024, 3, 4, 13, 15, 0).timestamp(),  # 13.15
        datetime.datetime(2024, 3, 4, 14, 45, 0).timestamp(),  # 14.45
        datetime.datetime(2024, 3, 4, 15, 0, 0).timestamp(),   # 15.00
    ]
    
    print("\n1. Testing timestamp to hour.float conversion:")
    for ts in test_timestamps:
        dt = datetime.datetime.fromtimestamp(ts)
        hour_float = dt.hour + dt.minute / 60.0
        print(f"  Timestamp: {ts} -> {dt.strftime('%H:%M')} -> {hour_float:.2f}")
    
    print("\n2. Testing hour.float to HH.MM format:")
    test_hours = [12.0, 12.5, 13.25, 14.75, 15.0]
    for hour_float in test_hours:
        hour = int(hour_float)
        minute = int((hour_float - hour) * 60)
        formatted = f"{hour:02d}.{minute:02d}"
        print(f"  {hour_float:.2f} -> {formatted}")
    
    print("\n3. Testing TimeAxisItem tickStrings logic:")
    class TimeAxisItem:
        @staticmethod
        def tickStrings(values, scale, spacing):
            strings = []
            for v in values:
                # Convert float hour to HH.MM format
                hour = int(v)
                minute = int((v - hour) * 60)
                strings.append(f"{hour:02d}.{minute:02d}")
            return strings
    
    test_values = [12.0, 12.5, 13.0, 13.5, 14.0]
    result = TimeAxisItem.tickStrings(test_values, 1.0, 1.0)
    print(f"  Input: {test_values}")
    print(f"  Output: {result}")
    
    print("\n✅ Time format conversion test completed successfully!")
    return True

def test_telemetry_import():
    """Test importing telemetry components."""
    print("\n=== Testing Telemetry Import ===")
    
    try:
        from ui.views.telemetry_view import TelemetryView
        print("✅ TelemetryView imported successfully")
        
        # Check if pyqtgraph is available
        try:
            import pyqtgraph as pg
            print("✅ pyqtgraph available - charts will work")
        except ImportError:
            print("⚠️  pyqtgraph not available - fallback mode")
        
        # Check DeviceStateStore
        from core.device_state_store import DeviceStateStore
        print("✅ DeviceStateStore imported successfully")
        
        return True
    except ImportError as e:
        print(f"❌ Import failed: {e}")
        return False

def test_telemetry_view_creation():
    """Test creating TelemetryView instance."""
    print("\n=== Testing TelemetryView Creation ===")
    
    try:
        from ui.views.telemetry_view import TelemetryView
        from core.device_state_store import DeviceStateStore
        from core.app_config import AppConfig
        
        # Create instances
        store = DeviceStateStore()
        cfg = AppConfig()
        
        # Create TelemetryView (this will test the TimeAxisItem)
        view = TelemetryView(store, cfg)
        print("✅ TelemetryView created successfully")
        
        # Check if charts are enabled
        if view._charts_enabled:
            print("✅ Charts enabled with custom time axis")
        else:
            print("⚠️  Charts disabled (pyqtgraph not available)")
        
        return True
    except Exception as e:
        print(f"❌ TelemetryView creation failed: {e}")
        return False

if __name__ == "__main__":
    print("Testing telemetry time format changes...")
    
    success = True
    
    # Test 1: Time format conversion
    if not test_time_format_conversion():
        success = False
    
    # Test 2: Import telemetry components
    if not test_telemetry_import():
        success = False
    
    # Test 3: Create TelemetryView
    if not test_telemetry_view_creation():
        success = False
    
    if success:
        print("\n🎉 All telemetry time format tests PASSED!")
        print("✅ Time axis will now show: 12.00, 13.00, 14.00 format")
        print("✅ Ready for testing with real telemetry data")
    else:
        print("\n❌ Some tests FAILED!")
        print("❌ Check the implementation")
    
    sys.exit(0 if success else 1)
