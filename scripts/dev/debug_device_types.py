#!/usr/bin/env python3
"""
Debug script to check device types detection
"""
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).resolve().parent
sys.path.insert(0, str(project_root))

from core.device_state_store import DeviceStateStore

def main():
    store = DeviceStateStore()
    
    print("=== Device Types Debug ===")
    print(f"Total devices in store: {len(store._devices)}")
    print()
    
    for path, snap in store._devices.items():
        print(f"Device: {path}")
        print(f"  Model: {snap.model}")
        print(f"  Device Type: {snap.device_type}")
        print(f"  Health: {snap.health_status}")
        print(f"  Rotation Rate: {getattr(snap, 'rotation_rate', 'N/A')}")
        print()
    
    print("=== Icon Mapping Test ===")
    from ui.main_window import MainWindow
    from PyQt6.QtWidgets import QApplication
    
    app = QApplication(sys.argv) if not QApplication.instance() else QApplication.instance()
    main_window = MainWindow()
    
    for path, snap in store._devices.items():
        icon = main_window._get_device_icon(snap.device_type)
        icon_name = icon.name() if not icon.isNull() else "Null icon"
        print(f"{path} ({snap.device_type}) -> {icon_name}")

if __name__ == "__main__":
    main()
