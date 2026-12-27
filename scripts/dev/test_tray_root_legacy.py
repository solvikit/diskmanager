#!/usr/bin/env python3
"""
Ручной интерактивный тест системного трея для DiskManager.

NOTE: Этот файл НЕ является pytest-тестом.
  - pytest его не собирает (pytest.ini: testpaths = tests).
  - Для unit-тестов трея используйте tests/test_tray.py.
  - Запуск только вручную: python3 test_tray.py
"""

import sys
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu, QMessageBox
from PyQt6.QtGui import QIcon, QAction
from PyQt6.QtCore import QCoreApplication


def test_tray():
    """Тест работы системного трея"""
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    
    print("=== Тест системного трея ===")
    print(f"SystemTrayAvailable: {QSystemTrayIcon.isSystemTrayAvailable()}")
    
    # Пробуем разные иконки
    icons_to_test = [
        ("Системная drive-harddisk", QIcon.fromTheme("drive-harddisk")),
        ("Системная computer", QIcon.fromTheme("computer")),
        ("Системная home", QIcon.fromTheme("home")),
        ("Пустая иконка", QIcon()),
    ]
    
    for name, icon in icons_to_test:
        is_null = icon.isNull()
        print(f"Иконка '{name}': null={is_null}")
        if not is_null:
            # Пробуем создать трей с этой иконкой
            tray = QSystemTrayIcon(icon)
            tray.setToolTip(f"Тест: {name}")
            
            menu = QMenu()
            quit_action = QAction("Выход", menu)
            quit_action.triggered.connect(app.quit)
            menu.addAction(quit_action)
            tray.setContextMenu(menu)
            
            tray.show()
            print(f"  → Трей с иконкой '{name}' показан")
            
            # Ждём немного
            app.processEvents()
            
            # Проверяем видимость
            is_visible = tray.isVisible()
            geometry = tray.geometry()
            print(f"  → Видимость: {is_visible}")
            print(f"  → Геометрия: {geometry}")
            print()
            
            if is_visible:
                print("✅ Рабочая иконка найдена!")
                print(f"Используем: {name}")
                return app, tray, name
    
    # Если ничего не сработало
    msg = QMessageBox()
    msg.setIcon(QMessageBox.Icon.Critical)
    msg.setWindowTitle("Ошибка трея")
    msg.setText("Не удалось создать иконку в системном трее")
    msg.setInformativeText("Возможные причины:\n"
                         "• Wayland без поддержки трея\n"
                         "• Отключен системный трей\n"
                         "• Проблемы с PyQt6")
    msg.exec()
    return None, None, None


if __name__ == "__main__":
    app, tray, icon_name = test_tray()

    if tray:
        print(f"Запускаем приложение с иконкой: {icon_name}")
        sys.exit(app.exec())
    else:
        print("❌ Не удалось инициализировать трей")
        sys.exit(1)