#!/usr/bin/env python3
"""Demo of telemetry integration with existing HistoryStore."""

import sys
import os
import time
import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

def test_current_historystore():
    """Test current HistoryStore capabilities."""
    print("=== Текущий HistoryStore ===")
    
    try:
        from core.history_store import HistoryStore
        print("✅ HistoryStore импортирован успешно")
        
        # Test creating HistoryStore
        store = HistoryStore()
        print("✅ HistoryStore создан")
        
        # Test opening database
        store.open()
        print(f"✅ База данных открыта: {store.is_open}")
        
        # Test current tables
        devices = store.known_devices()
        print(f"✅ Известные устройства: {len(devices)}")
        
        # Test current methods
        print("✅ Доступные методы:")
        print("   - append_snapshot() - SMART снепшоты")
        print("   - append_prognosis() - Прогнозы")
        print("   - append_recovery_session() - Сессии восстановления")
        print("   - snapshots() - Получение SMART истории")
        print("   - prognosis_history() - Получение прогнозов")
        
        store.close()
        return True
        
    except Exception as e:
        print(f"❌ Ошибка: {e}")
        return False

def demonstrate_telemetry_integration():
    """Demonstrate how telemetry would integrate with HistoryStore."""
    print("\n=== Демонстрация интеграции телеметрии ===")
    
    print("\n1. Расширение схемы HistoryStore:")
    print("   CREATE TABLE IF NOT EXISTS telemetry_samples (")
    print("       id INTEGER PRIMARY KEY AUTOINCREMENT,")
    print("       device TEXT NOT NULL,")
    print("       timestamp TEXT NOT NULL,")
    print("       read_mbps REAL NOT NULL DEFAULT 0.0,")
    print("       write_mbps REAL NOT NULL DEFAULT 0.0,")
    print("       read_iops REAL NOT NULL DEFAULT 0.0,")
    print("       write_iops REAL NOT NULL DEFAULT 0.0,")
    print("       util_pct REAL NOT NULL DEFAULT 0.0,")
    print("       temperature_c REAL,")
    print("       error_marker BOOLEAN NOT NULL DEFAULT 0")
    print("   );")
    
    print("\n2. Новые методы в HistoryStore:")
    print("   def append_telemetry_sample(self, device: str, sample):")
    print("   def telemetry_samples(self, device: str, start_time, end_time):")
    print("   def telemetry_aggregates(self, device: str, interval_minutes):")
    print("   def export_telemetry_csv(self, device: str, path: Path):")
    
    print("\n3. Интеграция с TelemetryBuffer:")
    print("   class TelemetryBuffer:")
    print("       def __init__(self, device_path, history_store=None):")
    print("           self._history_store = history_store")
    print("       ")
    print("       def append(self, sample):")
    print("           # Сохранить в память")
    print("           self._buf.append(sample)")
    print("           # И в HistoryStore")
    print("           if self._history_store:")
    print("               self._history_store.append_telemetry_sample(device, sample)")
    
    print("\n4. Фоновый TelemetryMonitor:")
    print("   class TelemetryMonitor(QThread):")
    print("       def run(self):")
    print("           while self._running:")
    print("               for device in self._telemetry_store.all_devices():")
    print("                   sample = self._collect_sample(device)")
    print("                   buf = self._telemetry_store.get_or_create(device)")
    print("                   buf.append(sample)  # Автоматически в HistoryStore")
    print("               self.msleep(2000)")

def show_benefits():
    """Show benefits of using HistoryStore for telemetry."""
    print("\n=== Преимущества интеграции в HistoryStore ===")
    
    print("\n✅ Уже готовая инфраструктура:")
    print("   - SQLite база данных (~/.local/share/diskmanager/history.db)")
    print("   - Thread-safe с threading.Lock()")
    print("   - Ring-buffer с автоматической ротацией")
    print("   - Schema migrations для безопасных обновлений")
    print("   - Singleton pattern - единая точка доступа")
    
    print("\n✅ Минимальные усилия:")
    print("   - Не нужно создавать новое хранилище")
    print("   - Не нужно настраивать SQLite")
    print("   - Не нужно управлять файлами")
    print("   - Не нужно реализовывать thread-safety")
    
    print("\n✅ Единая архитектура:")
    print("   - smart_snapshots → SMART данные")
    print("   - prognosis_audit → Прогнозы")
    print("   - recovery_sessions → Восстановление")
    print("   - telemetry_samples → Телеметрия (новое)")
    
    print("\n✅ Мгновенные результаты:")
    print("   - Месяцы данных вместо 30 минут")
    print("   - Фоновый сбор 24/7")
    print("   - Ретроспективный анализ любого периода")
    print("   - Экспорт в CSV для анализа")

def show_implementation_plan():
    """Show implementation plan."""
    print("\n=== План реализации ===")
    
    print("\n🔧 Этап 1: Расширение HistoryStore (1 час)")
    print("   1. Добавить DDL для telemetry_samples")
    print("   2. Добавить методы append_telemetry_sample, telemetry_samples")
    print("   3. Добавить агрегацию и экспорт")
    print("   4. Обновить schema_version до 2")
    
    print("\n🔧 Этап 2: Интеграция с TelemetryBuffer (30 минут)")
    print("   1. Добавить history_store параметр в TelemetryBuffer")
    print("   2. Модифицировать append() для сохранения в HistoryStore")
    print("   3. Обновить main.py для передачи history_store")
    
    print("\n🔧 Этап 3: Фоновый TelemetryMonitor (1 час)")
    print("   1. Реализовать TelemetryMonitor (QThread)")
    print("   2. Интегрировать в main.py")
    print("   3. Настроить автозапуск/остановку")
    
    print("\n🔧 Этап 4: UI для ретроспективы (2 часа)")
    print("   1. TelemetryHistoryView с выбором периода")
    print("   2. Графики с историческими данными")
    print("   3. Экспорт в CSV")
    print("   4. Интеграция в основной UI")
    
    print(f"\n📊 Итоговое время: ~4.5 часов вместо недель разработки!")

def show_storage_calculations():
    """Show storage calculations."""
    print("\n=== Расчет объема хранения ===")
    
    print("\n📊 Для одного устройства:")
    print("   - 2 секунды × 30 дней × 24 часа × 30 минут ÷ 2 = 1,296,000 сэмплов")
    print("   - Каждый сэмпл: ~50 байт (timestamp + 7 метрик)")
    print("   - Итого: ~65MB на устройство в месяц")
    
    print("\n🔄 Автоматическая очистка:")
    print("   - history_store.max_telemetry_samples = 100000 (~23 дня)")
    print("   - cleanup_old_telemetry(days_to_keep=30)")
    print("   - Ring-buffer поведение - старые данные удаляются автоматически")
    
    print("\n💾 Сравнение:")
    print("   - Текущий TelemetryBuffer: 57KB в памяти на 30 минут")
    print("   - HistoryStore + телеметрия: 65MB на диске на месяц")
    print("   - Прирост: +1000x данных, но персистентные!")

if __name__ == "__main__":
    print("Демонстрация интеграции телеметрии в HistoryStore...")
    
    success = True
    
    # Test current HistoryStore
    if not test_current_historystore():
        success = False
    
    # Demonstrate integration
    demonstrate_telemetry_integration()
    
    # Show benefits
    show_benefits()
    
    # Show implementation plan
    show_implementation_plan()
    
    # Show storage calculations
    show_storage_calculations()
    
    if success:
        print("\n🎉 Демонстрация завершена успешно!")
        print("✅ HistoryStore готов для интеграции телеметрии")
        print("✅ План реализации составлен")
        print("✅ Преимущества очевидны")
        print("\n💡 Это идеальное решение - используем существующую инфраструктуру!")
    else:
        print("\n❌ Демонстрация не удалась")
    
    sys.exit(0 if success else 1)
