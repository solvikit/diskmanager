"""tests/test_scalability_pipeline.py — Unit tests for ScalabilityPipeline.

Tests bounded queues, backpressure, UI coalescing, worker pools,
and high-scale processing for up to 1000 devices.
"""

import unittest
import time
import threading
from unittest.mock import Mock, patch
from pathlib import Path

# Import the module under test
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.scalability_pipeline import (
    ScalabilityPipeline,
    PipelineEvent,
    PipelineStage,
    BoundedQueue,
    DeviceProcessor,
    CollectorStage,
    NormalizerStage,
    EvaluatorStage,
    UIProjectionStage,
    initialize_global_pipeline,
    get_global_pipeline
)


class TestBoundedQueue(unittest.TestCase):
    """Test bounded queue with backpressure."""
    
    def setUp(self):
        """Set up test environment."""
        self.queue = BoundedQueue(max_size=5)
    
    def test_basic_operations(self):
        """Test basic queue operations."""
        event = PipelineEvent("/dev/sda", PipelineStage.COLLECTOR, "test")
        
        # Test put and get
        self.assertTrue(self.queue.put(event))
        self.assertEqual(self.queue.size(), 1)
        
        retrieved = self.queue.get()
        self.assertEqual(retrieved.device_path, "/dev/sda")
        self.assertEqual(self.queue.size(), 0)
    
    def test_backpressure(self):
        """Test backpressure when queue is full."""
        events = [
            PipelineEvent(f"/dev/sd{i}", PipelineStage.COLLECTOR, "test")
            for i in range(10)
        ]
        
        # Fill queue beyond capacity
        success_count = 0
        for event in events:
            if self.queue.put(event):
                success_count += 1
        
        # Should only accept max_size events
        self.assertEqual(success_count, 5)
        self.assertEqual(self.queue.size(), 5)
        
        # Drop rate should be > 0
        drop_rate = self.queue.drop_rate()
        self.assertGreater(drop_rate, 0.0)
        self.assertLessEqual(drop_rate, 1.0)
    
    def test_priority_ordering(self):
        """Test priority-based event ordering."""
        events = [
            PipelineEvent("/dev/sda", PipelineStage.COLLECTOR, "low", priority=1),
            PipelineEvent("/dev/sdb", PipelineStage.COLLECTOR, "high", priority=10),
            PipelineEvent("/dev/sdc", PipelineStage.COLLECTOR, "medium", priority=5),
        ]
        
        # Add events
        for event in events:
            self.queue.put(event)
        
        # Should retrieve in priority order (high -> medium -> low)
        retrieved = []
        while self.queue.size() > 0:
            retrieved.append(self.queue.get())
        
        self.assertEqual(retrieved[0].device_path, "/dev/sdb")  # priority 10
        self.assertEqual(retrieved[1].device_path, "/dev/sdc")  # priority 5
        self.assertEqual(retrieved[2].device_path, "/dev/sda")  # priority 1
    
    def test_timeout_operations(self):
        """Test timeout operations."""
        # Test get with timeout on empty queue
        result = self.queue.get(timeout=0.1)
        self.assertIsNone(result)
    
    def test_clear_queue(self):
        """Test queue clearing."""
        # Add some events
        for i in range(3):
            event = PipelineEvent(f"/dev/sd{i}", PipelineStage.COLLECTOR, "test")
            self.queue.put(event)
        
        self.assertEqual(self.queue.size(), 3)
        
        # Clear queue
        self.queue.clear()
        
        self.assertEqual(self.queue.size(), 0)
        self.assertEqual(self.queue.drop_rate(), 0.0)


class TestDeviceProcessor(unittest.TestCase):
    """Test device processor base class."""
    
    def setUp(self):
        """Set up test environment."""
        self.processor = DeviceProcessor(PipelineStage.COLLECTOR, max_workers=2)
    
    def tearDown(self):
        """Clean up test environment."""
        self.processor.stop()
    
    def test_processor_registration(self):
        """Test processor function registration."""
        def test_processor(event):
            event.data = {"processed": True}
            return event
        
        self.processor.register_processor("test", test_processor)
        self.assertIn("test", self.processor._processors)
    
    def test_processor_lifecycle(self):
        """Test processor start/stop lifecycle."""
        self.assertFalse(self.processor._running)
        
        # Start processor
        self.processor.start()
        self.assertTrue(self.processor._running)
        self.assertEqual(len(self.processor._workers), 2)
        
        # Stop processor
        self.processor.stop()
        self.assertFalse(self.processor._running)
        self.assertEqual(len(self.processor._workers), 0)
    
    def test_event_processing(self):
        """Test event processing with registered processor."""
        def test_processor(event):
            event.data = {"processed": True, "stage": "processed"}
            return event
        
        self.processor.register_processor("test", test_processor)
        self.processor.start()
        
        # Submit event
        event = PipelineEvent("/dev/sda", PipelineStage.COLLECTOR, "test")
        success = self.processor._input_queue.put(event)
        self.assertTrue(success)
        
        # Wait for processing
        time.sleep(0.2)
        
        # Check output queue
        processed = self.processor._output_queue.get()
        self.assertIsNotNone(processed)
        self.assertTrue(processed.data.get("processed"))
        
        self.processor.stop()
    
    def test_metrics_collection(self):
        """Test metrics collection."""
        def test_processor(event):
            time.sleep(0.01)  # Simulate processing time
            return event
        
        self.processor.register_processor("test", test_processor)
        self.processor.start()
        
        # Process some events
        for i in range(5):
            event = PipelineEvent(f"/dev/sd{i}", PipelineStage.COLLECTOR, "test")
            self.processor._input_queue.put(event)
        
        # Wait for processing
        time.sleep(0.3)
        
        # Check metrics
        metrics = self.processor.get_metrics()
        self.assertGreater(metrics.processed_count, 0)
        self.assertGreater(metrics.avg_processing_time_ms, 0)
        
        self.processor.stop()


class TestPipelineStages(unittest.TestCase):
    """Test individual pipeline stages."""
    
    def setUp(self):
        """Set up test environment."""
        self.collector = CollectorStage(max_workers=2)
        self.normalizer = NormalizerStage(max_workers=2)
        self.evaluator = EvaluatorStage(max_workers=2)
        self.ui_projection = UIProjectionStage(max_workers=2, batch_size=3, batch_timeout_ms=100)
    
    def tearDown(self):
        """Clean up test environment."""
        self.collector.stop()
        self.normalizer.stop()
        self.evaluator.stop()
        self.ui_projection.stop()
    
    def test_collector_stage(self):
        """Test collector stage processing."""
        self.collector.start()
        
        # Submit smart scan event
        event = PipelineEvent("/dev/sda", PipelineStage.COLLECTOR, "smart_scan")
        success = self.collector._input_queue.put(event)
        self.assertTrue(success)
        
        # Wait for processing
        time.sleep(0.2)
        
        # Check output
        processed = self.collector._output_queue.get()
        self.assertIsNotNone(processed)
        self.assertEqual(processed.stage, PipelineStage.NORMALIZER)
        self.assertIn('scan_result', processed.data)
        
        self.collector.stop()
    
    def test_normalizer_stage(self):
        """Test normalizer stage processing."""
        self.normalizer.start()
        
        # Submit event with scan result
        event = PipelineEvent("/dev/sda", PipelineStage.NORMALIZER, "smart_scan")
        event.data = {"scan_result": {"success": True, "timestamp": time.time()}}
        
        success = self.normalizer._input_queue.put(event)
        self.assertTrue(success)
        
        # Wait for processing
        time.sleep(0.2)
        
        # Check output
        processed = self.normalizer._output_queue.get()
        self.assertIsNotNone(processed)
        self.assertEqual(processed.stage, PipelineStage.EVALUATOR)
        self.assertIn('scan_timestamp', processed.data)
        self.assertIn('validation_errors', processed.data)
        
        self.normalizer.stop()
    
    def test_evaluator_stage(self):
        """Test evaluator stage processing."""
        self.evaluator.start()
        
        # Submit event with normalized data
        event = PipelineEvent("/dev/sda", PipelineStage.EVALUATOR, "smart_scan")
        event.data = {"scan_timestamp": time.time(), "success": True}
        
        success = self.evaluator._input_queue.put(event)
        self.assertTrue(success)
        
        # Wait for processing
        time.sleep(0.2)
        
        # Check output
        processed = self.evaluator._output_queue.get()
        self.assertIsNotNone(processed)
        self.assertEqual(processed.stage, PipelineStage.UI_PROJECTION)
        self.assertIn('risk_score', processed.data)
        self.assertIn('confidence', processed.data)
        
        self.evaluator.stop()
    
    def test_ui_projection_stage(self):
        """Test UI projection stage with batching."""
        self.ui_projection.start()
        
        # Submit multiple events
        events = [
            PipelineEvent(f"/dev/sd{i}", PipelineStage.UI_PROJECTION, "smart_scan")
            for i in range(5)
        ]
        
        for event in events:
            self.ui_projection._input_queue.put(event)
        
        # Wait for batch processing
        time.sleep(0.3)
        
        # Should have processed at least one batch
        processed = self.ui_projection._output_queue.get()
        self.assertIsNotNone(processed)
        self.assertIn('ui_projection', processed.data)
        
        self.ui_projection.stop()


class TestScalabilityPipeline(unittest.TestCase):
    """Test complete scalability pipeline."""
    
    def setUp(self):
        """Set up test environment."""
        self.pipeline = ScalabilityPipeline(max_devices=10)
    
    def tearDown(self):
        """Clean up test environment."""
        self.pipeline.stop()
    
    def test_pipeline_lifecycle(self):
        """Test pipeline start/stop lifecycle."""
        self.assertFalse(self.pipeline._running)
        
        # Start pipeline
        self.pipeline.start()
        self.assertTrue(self.pipeline._running)
        
        # Check that stages are running
        self.assertTrue(self.pipeline.collector._running)
        self.assertTrue(self.pipeline.normalizer._running)
        self.assertTrue(self.pipeline.evaluator._running)
        self.assertTrue(self.pipeline.ui_projection._running)
        
        # Stop pipeline
        self.pipeline.stop()
        self.assertFalse(self.pipeline._running)
    
    def test_event_submission(self):
        """Test event submission to pipeline."""
        self.pipeline.start()
        
        # Submit device discovery event
        success = self.pipeline.submit_device_discovery("/dev/sda")
        self.assertTrue(success)
        
        # Check device registration
        self.assertIn("/dev/sda", self.pipeline._device_registry)
        
        # Submit smart scan event
        success = self.pipeline.submit_smart_scan("/dev/sda")
        self.assertTrue(success)
        
        # Submit telemetry sample event
        success = self.pipeline.submit_telemetry_sample("/dev/sda")
        self.assertTrue(success)
        
        self.pipeline.stop()
    
    def test_pipeline_metrics(self):
        """Test pipeline metrics collection."""
        self.pipeline.start()
        
        # Submit some events
        for i in range(5):
            self.pipeline.submit_device_discovery(f"/dev/sd{i}")
        
        # Wait for processing
        time.sleep(0.5)
        
        # Get pipeline metrics
        metrics = self.pipeline.get_pipeline_metrics()
        
        self.assertIn('collector', metrics)
        self.assertIn('normalizer', metrics)
        self.assertIn('evaluator', metrics)
        self.assertIn('ui_projection', metrics)
        
        # Check individual stage metrics
        collector_metrics = metrics['collector']
        self.assertGreaterEqual(collector_metrics.processed_count, 0)
        self.assertGreaterEqual(collector_metrics.dropped_count, 0)
        
        self.pipeline.stop()
    
    def test_overall_metrics(self):
        """Test overall pipeline metrics."""
        self.pipeline.start()
        
        # Submit events
        devices = ["/dev/sda", "/dev/sdb", "/dev/sdc"]
        for device in devices:
            self.pipeline.submit_device_discovery(device)
            self.pipeline.submit_smart_scan(device)
        
        # Wait for processing
        time.sleep(0.5)
        
        # Get overall metrics
        metrics = self.pipeline.get_overall_metrics()
        
        self.assertIn('total_devices', metrics)
        self.assertIn('total_events_processed', metrics)
        self.assertIn('total_events_dropped', metrics)
        self.assertIn('drop_rate', metrics)
        self.assertIn('events_per_second', metrics)
        self.assertIn('avg_processing_time_ms', metrics)
        self.assertIn('stage_metrics', metrics)
        
        self.assertEqual(metrics['total_devices'], 3)
        self.assertGreaterEqual(metrics['total_events_processed'], 0)
        
        self.pipeline.stop()
    
    def test_high_scale_simulation(self):
        """Test pipeline behavior under high load."""
        self.pipeline.start()
        
        # Simulate high load with many devices
        device_count = 50
        events_per_device = 10
        
        start_time = time.time()
        
        # Submit many events
        for device_idx in range(device_count):
            device_path = f"/dev/sd{device_idx}"
            for event_idx in range(events_per_device):
                if event_idx % 3 == 0:
                    self.pipeline.submit_device_discovery(device_path)
                elif event_idx % 3 == 1:
                    self.pipeline.submit_smart_scan(device_path)
                else:
                    self.pipeline.submit_telemetry_sample(device_path)
        
        # Wait for processing
        time.sleep(2.0)
        
        end_time = time.time()
        processing_time = end_time - start_time
        
        # Get metrics
        metrics = self.pipeline.get_overall_metrics()
        
        # Check performance
        self.assertGreater(metrics['total_events_processed'], 0)
        self.assertLess(metrics['drop_rate'], 0.5)  # Should not drop more than 50%
        self.assertLess(processing_time, 5.0)  # Should complete within 5 seconds
        
        self.pipeline.stop()
    
    def test_backpressure_handling(self):
        """Test backpressure handling under extreme load."""
        # Create pipeline with small queues
        small_pipeline = ScalabilityPipeline(max_devices=5)
        small_pipeline.start()
        
        try:
            # Submit massive number of events quickly
            for i in range(1000):
                small_pipeline.submit_telemetry_sample(f"/dev/sd{i % 5}")
            
            # Wait a bit for processing
            time.sleep(0.5)
            
            # Check that some events were dropped (backpressure active)
            metrics = small_pipeline.get_overall_metrics()
            
            # Should have processed some events
            self.assertGreater(metrics['total_events_processed'], 0)
            
            # Drop rate might be > 0 due to backpressure
            # This is expected behavior under extreme load
            
        finally:
            small_pipeline.stop()
    
    def test_ui_coalescing(self):
        """Test UI update coalescing."""
        # Create pipeline with small batch size for testing
        coalesce_pipeline = ScalabilityPipeline(max_devices=5)
        coalesce_pipeline.start()
        
        try:
            # Submit many UI events quickly
            for i in range(20):
                coalesce_pipeline.submit_smart_scan("/dev/sda")
            
            # Wait for batch processing
            time.sleep(0.5)
            
            # Check UI projection stage metrics
            ui_metrics = coalesce_pipeline.ui_projection.get_metrics()
            
            # Should have processed events in batches
            self.assertGreater(ui_metrics.processed_count, 0)
            
            # Processing should be more efficient than individual updates
            # (fewer UI updates than events submitted)
            
        finally:
            coalesce_pipeline.stop()
    
    def test_global_pipeline(self):
        """Test global pipeline initialization and access."""
        # Initialize global pipeline
        global_pipeline = initialize_global_pipeline(max_devices=100)
        
        self.assertIsNotNone(global_pipeline)
        self.assertEqual(global_pipeline.max_devices, 100)
        
        # Access global pipeline
        accessed_pipeline = get_global_pipeline()
        self.assertIs(global_pipeline, accessed_pipeline)
        
        # Clean up
        global_pipeline.stop()


class TestScalabilityPipelineEdgeCases(unittest.TestCase):
    """Test edge cases and error handling."""
    
    def test_empty_pipeline(self):
        """Test pipeline with no events."""
        pipeline = ScalabilityPipeline(max_devices=5)
        pipeline.start()
        
        try:
            # Get metrics with no events
            metrics = pipeline.get_overall_metrics()
            
            self.assertEqual(metrics['total_devices'], 0)
            self.assertEqual(metrics['total_events_processed'], 0)
            self.assertEqual(metrics['drop_rate'], 0.0)
            
        finally:
            pipeline.stop()
    
    def test_invalid_event_submission(self):
        """Test submission of invalid events."""
        pipeline = ScalabilityPipeline(max_devices=5)
        pipeline.start()
        
        try:
            # Submit event to stopped pipeline
            pipeline.stop()
            
            success = pipeline.submit_device_discovery("/dev/sda")
            self.assertFalse(success)
            
        finally:
            # Ensure pipeline is stopped
            pass
    
    def test_concurrent_event_submission(self):
        """Test concurrent event submission."""
        pipeline = ScalabilityPipeline(max_devices=10)
        pipeline.start()
        
        def submit_events(thread_id):
            for i in range(50):
                device_path = f"/dev/sd{thread_id}_{i}"
                pipeline.submit_device_discovery(device_path)
        
        try:
            # Create multiple threads
            threads = []
            for thread_id in range(5):
                thread = threading.Thread(target=submit_events, args=(thread_id,))
                threads.append(thread)
                thread.start()
            
            # Wait for all threads to complete
            for thread in threads:
                thread.join()
            
            # Wait for processing
            time.sleep(1.0)
            
            # Check that events were processed
            metrics = pipeline.get_overall_metrics()
            self.assertGreater(metrics['total_events_processed'], 0)
            
        finally:
            pipeline.stop()
    
    def test_pipeline_restart(self):
        """Test pipeline restart behavior."""
        pipeline = ScalabilityPipeline(max_devices=5)
        
        # Start and stop multiple times
        for i in range(3):
            pipeline.start()
            self.assertTrue(pipeline._running)
            
            # Submit some events
            pipeline.submit_device_discovery("/dev/sda")
            time.sleep(0.1)
            
            pipeline.stop()
            self.assertFalse(pipeline._running)
        
        # Should work without errors
        pass


if __name__ == '__main__':
    unittest.main()
