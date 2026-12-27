"""tests/test_feature_store.py — Unit tests for FeatureStore predictive signals.

Tests predictive signal collection, latency percentiles, thermal variance,
SMART trends, and advisory scoring without ML authority override.
"""

import unittest
import tempfile
import time
from unittest.mock import Mock, patch
from pathlib import Path

# Import the module under test
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.feature_store import (
    FeatureStore, 
    LatencyMetrics, 
    ReliabilityMetrics, 
    ThermalMetrics, 
    SmartTrendMetrics,
    AdvisoryScore,
    initialize_global_feature_store,
    get_global_feature_store
)


class TestFeatureStore(unittest.TestCase):
    """Test cases for FeatureStore predictive signals."""
    
    def setUp(self):
        """Set up test environment."""
        self.feature_store = FeatureStore(max_samples=100)
        self.test_device = "/dev/sda"
    
    def tearDown(self):
        """Clean up test environment."""
        self.feature_store.clear_device_data(self.test_device)
    
    def test_latency_metrics_calculation(self):
        """Test latency percentiles calculation."""
        # Record some latency data
        latencies = [10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 100, 150, 200, 500]
        for latency in latencies:
            self.feature_store.record_operation_latency(self.test_device, latency)
        
        # Get latency metrics
        metrics = self.feature_store.get_latency_metrics(self.test_device)
        
        self.assertIsNotNone(metrics)
        self.assertEqual(metrics.sample_count, len(latencies))
        self.assertGreater(metrics.p50_ms, 0)
        self.assertGreater(metrics.p95_ms, metrics.p50_ms)
        self.assertGreater(metrics.p99_ms, metrics.p95_ms)
        self.assertGreater(metrics.p999_ms, metrics.p99_ms)
        
        # Check specific percentiles
        self.assertAlmostEqual(metrics.p50_ms, 40.0, places=1)  # Median of latencies
        self.assertGreater(metrics.p95_ms, 100.0)  # 95th percentile should be > 100ms
    
    def test_reliability_metrics_calculation(self):
        """Test reliability metrics (timeout/retry/error rates)."""
        # Record some reliability events
        for _ in range(10):
            self.feature_store.record_timeout(self.test_device)
        for _ in range(25):
            self.feature_store.record_retry(self.test_device)
        for _ in range(5):
            self.feature_store.record_error(self.test_device)
        for _ in range(100):
            self.feature_store.record_operation_latency(self.test_device, 10.0)
        
        # Get reliability metrics
        metrics = self.feature_store.get_reliability_metrics(self.test_device)
        
        self.assertIsNotNone(metrics)
        self.assertEqual(metrics.timeout_rate, 10.0)
        self.assertEqual(metrics.retry_rate, 25.0)
        self.assertEqual(metrics.error_rate, 5.0)
        self.assertEqual(metrics.total_operations, 100)
    
    def test_thermal_metrics_calculation(self):
        """Test thermal variance and cycle tracking."""
        # Record temperature data over time
        base_time = time.time()
        temperatures = [30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44]
        
        for i, temp in enumerate(temperatures):
            timestamp = base_time + i * 300  # 5 minutes intervals
            self.feature_store.record_temperature(self.test_device, temp)
            # Simulate cycle count
            self.feature_store.record_cycle_count(self.test_device, 193, 1000 + i * 10)
        
        # Get thermal metrics
        metrics = self.feature_store.get_thermal_metrics(self.test_device)
        
        self.assertIsNotNone(metrics)
        self.assertEqual(metrics.current_temp_c, 44.0)  # Last temperature
        self.assertGreater(metrics.temp_variance_c, 0.0)  # Should have variance
        self.assertGreaterEqual(metrics.thermal_stability_score, 0.0)
        self.assertLessEqual(metrics.thermal_stability_score, 1.0)
        self.assertGreater(metrics.cycle_rate_per_hour, 0.0)
    
    def test_smart_trend_metrics(self):
        """Test SMART attribute trend velocity calculation."""
        # Record SMART attribute data over time
        base_time = time.time()
        raw_values = [1000, 1010, 1025, 1045, 1070, 1100, 1135, 1175, 1220, 1270]
        
        for i, value in enumerate(raw_values):
            timestamp = base_time + i * 86400  # Daily intervals
            self.feature_store.record_smart_attribute(
                self.test_device, 5, "Reallocated_Sector_Ct", value
            )
        
        # Get SMART trend metrics
        metrics = self.feature_store.get_smart_trend_metrics(self.test_device, 5)
        
        self.assertIsNotNone(metrics)
        self.assertEqual(metrics.attribute_id, 5)
        self.assertEqual(metrics.attribute_name, "Reallocated_Sector_Ct")
        self.assertEqual(metrics.raw_value, 1270)  # Last value
        self.assertGreater(metrics.trend_velocity_per_day, 0.0)  # Should be increasing
        self.assertGreaterEqual(metrics.confidence, 0.0)
        self.assertLessEqual(metrics.confidence, 1.0)
    
    def test_advisory_score_calculation(self):
        """Test rule-based advisory scoring."""
        # Set up conditions that should trigger rules
        # High latency
        for _ in range(20):
            self.feature_store.record_operation_latency(self.test_device, 1500)  # > 1 second
        
        # High retry rate
        for _ in range(10):
            self.feature_store.record_retry(self.test_device)
        
        # High temperature
        for _ in range(10):
            self.feature_store.record_temperature(self.test_device, 65)  # > 60°C
        
        # Calculate advisory score
        score = self.feature_store.calculate_advisory_score(self.test_device)
        
        self.assertIsInstance(score, AdvisoryScore)
        self.assertEqual(score.device_path, self.test_device)
        self.assertGreater(score.overall_score, 0.0)
        self.assertLessEqual(score.overall_score, 1.0)
        self.assertGreater(score.confidence, 0.0)
        self.assertLessEqual(score.confidence, 1.0)
        
        # Check that rules were triggered
        self.assertIn("latency_p95_high", score.triggered_rules)
        self.assertIn("retry_rate_high", score.triggered_rules)
        self.assertIn("temperature_high", score.triggered_rules)
    
    def test_device_summary(self):
        """Test comprehensive device summary."""
        # Add some data
        self.feature_store.record_operation_latency(self.test_device, 50.0)
        self.feature_store.record_temperature(self.test_device, 35.0)
        self.feature_store.record_smart_attribute(self.test_device, 5, "Test", 1000)
        
        # Get summary
        summary = self.feature_store.get_device_summary(self.test_device)
        
        self.assertIn('device_path', summary)
        self.assertIn('timestamp', summary)
        self.assertIn('latency_metrics', summary)
        self.assertIn('thermal_metrics', summary)
        self.assertIn('smart_trends', summary)
        self.assertIn('latest_advisory_score', summary)
        
        self.assertEqual(summary['device_path'], self.test_device)
    
    def test_clear_device_data(self):
        """Test clearing device data."""
        # Add some data
        self.feature_store.record_operation_latency(self.test_device, 50.0)
        self.feature_store.record_temperature(self.test_device, 35.0)
        
        # Verify data exists
        self.assertIsNotNone(self.feature_store.get_latency_metrics(self.test_device))
        
        # Clear data
        self.feature_store.clear_device_data(self.test_device)
        
        # Verify data is cleared
        self.assertIsNone(self.feature_store.get_latency_metrics(self.test_device))
        self.assertIsNone(self.feature_store.get_thermal_metrics(self.test_device))
    
    def test_advisory_score_storage(self):
        """Test advisory score storage and retrieval."""
        # Calculate and store advisory score
        score = self.feature_store.calculate_advisory_score(self.test_device)
        self.feature_store.store_advisory_score(score)
        
        # Retrieve stored scores
        scores = self.feature_store.get_advisory_scores(self.test_device, limit=5)
        
        self.assertEqual(len(scores), 1)
        self.assertEqual(scores[0].device_path, self.test_device)
        self.assertEqual(scores[0].overall_score, score.overall_score)
    
    def test_global_feature_store(self):
        """Test global feature store initialization and access."""
        # Initialize global feature store
        global_store = initialize_global_feature_store(max_samples=500)
        
        self.assertIsNotNone(global_store)
        self.assertEqual(global_store.max_samples, 500)
        
        # Access global store
        accessed_store = get_global_feature_store()
        self.assertIs(global_store, accessed_store)
        
        # Test with the global store
        accessed_store.record_operation_latency("/dev/sdb", 25.0)
        metrics = accessed_store.get_latency_metrics("/dev/sdb")
        self.assertIsNotNone(metrics)


class TestFeatureStoreEdgeCases(unittest.TestCase):
    """Test edge cases and error handling."""
    
    def setUp(self):
        """Set up test environment."""
        self.feature_store = FeatureStore(max_samples=10)  # Small max_samples for testing
        self.test_device = "/dev/sda"
    
    def test_insufficient_latency_data(self):
        """Test latency metrics with insufficient data."""
        # Add only a few latency samples
        for i in range(5):  # Less than minimum required
            self.feature_store.record_operation_latency(self.test_device, i * 10)
        
        # Should return None due to insufficient data
        metrics = self.feature_store.get_latency_metrics(self.test_device)
        self.assertIsNone(metrics)
    
    def test_no_thermal_data(self):
        """Test thermal metrics with no data."""
        metrics = self.feature_store.get_thermal_metrics(self.test_device)
        self.assertIsNone(metrics)
    
    def test_no_smart_trend_data(self):
        """Test SMART trend metrics with no data."""
        metrics = self.feature_store.get_smart_trend_metrics(self.test_device, 5)
        self.assertIsNone(metrics)
    
    def test_empty_advisory_score(self):
        """Test advisory score calculation with no data."""
        score = self.feature_store.calculate_advisory_score(self.test_device)
        
        self.assertIsInstance(score, AdvisoryScore)
        self.assertEqual(score.device_path, self.test_device)
        self.assertEqual(score.overall_score, 0.0)  # Should be zero with no data
        self.assertEqual(score.confidence, 0.0)  # Should be zero with no data
        self.assertEqual(len(score.triggered_rules), 0)  # No rules triggered
    
    def test_max_samples_rotation(self):
        """Test data rotation when max_samples is exceeded."""
        # Add more samples than max_samples
        for i in range(20):  # More than max_samples=10
            self.feature_store.record_operation_latency(self.test_device, i * 10)
        
        # Should only have the most recent samples
        metrics = self.feature_store.get_latency_metrics(self.test_device)
        self.assertIsNotNone(metrics)
        self.assertLessEqual(metrics.sample_count, 10)
    
    def test_concurrent_access(self):
        """Test thread safety with concurrent access."""
        import threading
        
        def record_data():
            for i in range(100):
                self.feature_store.record_operation_latency(self.test_device, i * 10)
                self.feature_store.record_temperature(self.test_device, 30 + i % 20)
        
        # Create multiple threads
        threads = [threading.Thread(target=record_data) for _ in range(5)]
        
        # Start all threads
        for thread in threads:
            thread.start()
        
        # Wait for all threads to complete
        for thread in threads:
            thread.join()
        
        # Should have data without corruption
        metrics = self.feature_store.get_latency_metrics(self.test_device)
        self.assertIsNotNone(metrics)
        self.assertGreater(metrics.sample_count, 0)


if __name__ == '__main__':
    unittest.main()
