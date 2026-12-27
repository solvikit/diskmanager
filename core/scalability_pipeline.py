"""core/scalability_pipeline.py — High-scale device processing pipeline.

Implements bounded queues, backpressure, and UI coalescing for
handling up to 1000 devices efficiently.

Architecture:
- Collector: I/O operations with bounded queues
- Normalizer: Data normalization and validation
- Evaluator: Risk assessment and feature extraction
- UI Projection: Batched UI updates
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from collections import deque, defaultdict
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


class PipelineStage(Enum):
    """Pipeline processing stages."""
    COLLECTOR = "collector"
    NORMALIZER = "normalizer"
    EVALUATOR = "evaluator"
    UI_PROJECTION = "ui_projection"


@dataclass
class PipelineEvent:
    """Event in the processing pipeline."""
    device_path: str
    stage: PipelineStage
    event_type: str
    data: Any = None
    timestamp: float = field(default_factory=time.time)
    priority: int = 0  # Higher = more important
    
    def __lt__(self, other):
        """Compare for priority queue ordering."""
        if not isinstance(other, PipelineEvent):
            return NotImplemented
        return self.priority > other.priority


@dataclass
class PipelineMetrics:
    """Pipeline performance metrics."""
    stage: PipelineStage
    processed_count: int = 0
    dropped_count: int = 0
    avg_processing_time_ms: float = 0.0
    queue_size: int = 0
    backpressure_active: bool = False
    last_update_time: float = field(default_factory=time.time)


class BoundedQueue:
    """Bounded queue with backpressure."""
    
    def __init__(self, max_size: int = 1000):
        self.max_size = max_size
        self._queue = queue.PriorityQueue(maxsize=max_size)
        self._lock = threading.Lock()
        self._dropped_count = 0
        self._total_count = 0
    
    def put(self, event: PipelineEvent) -> bool:
        """Put event in queue, return False if dropped due to backpressure."""
        with self._lock:
            self._total_count += 1
            try:
                self._queue.put_nowait(event)
                return True
            except queue.Full:
                self._dropped_count += 1
                return False
    
    def get(self, timeout: Optional[float] = None) -> Optional[PipelineEvent]:
        """Get event from queue."""
        try:
            if timeout is not None:
                return self._queue.get(timeout=timeout)
            else:
                return self._queue.get_nowait()
        except queue.Empty:
            return None
    
    def size(self) -> int:
        """Get current queue size."""
        return self._queue.qsize()
    
    def drop_rate(self) -> float:
        """Get drop rate (0-1)."""
        with self._lock:
            if self._total_count == 0:
                return 0.0
            return self._dropped_count / self._total_count
    
    def clear(self) -> None:
        """Clear queue."""
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._dropped_count = 0
            self._total_count = 0


class DeviceProcessor:
    """Base class for device processing stages."""
    
    def __init__(self, stage: PipelineStage, max_workers: int = 4):
        self.stage = stage
        self.max_workers = max_workers
        self._workers: List[threading.Thread] = []
        self._input_queue = BoundedQueue(max_size=1000)
        self._output_queue = BoundedQueue(max_size=1000)
        self._metrics = PipelineMetrics(stage=stage)
        self._running = False
        self._stop_event = threading.Event()
        
        # Worker function registry
        self._processors: Dict[str, Callable] = {}
        
    def register_processor(self, event_type: str, processor: Callable) -> None:
        """Register processor for specific event type."""
        self._processors[event_type] = processor
    
    def start(self) -> None:
        """Start processing workers."""
        if self._running:
            return
        
        self._running = True
        self._stop_event.clear()
        
        for i in range(self.max_workers):
            worker = threading.Thread(target=self._worker_loop, name=f"{self.stage.value}-worker-{i}")
            worker.daemon = True
            worker.start()
            self._workers.append(worker)
        
        logger.info(f"Started {self.max_workers} workers for {self.stage.value}")
    
    def stop(self) -> None:
        """Stop processing workers."""
        if not self._running:
            return
        
        self._running = False
        self._stop_event.set()
        
        for worker in self._workers:
            worker.join(timeout=5.0)
        
        self._workers.clear()
        logger.info(f"Stopped {self.stage.value} workers")
    
    def _worker_loop(self) -> None:
        """Main worker processing loop."""
        while self._running:
            try:
                # Get event with timeout
                event = self._input_queue.get(timeout=1.0)
                if event is None:
                    continue
                
                # Process event
                start_time = time.time()
                processed = self._process_event(event)
                processing_time = (time.time() - start_time) * 1000
                
                # Update metrics
                self._metrics.processed_count += 1
                if processed and self._output_queue.put(processed):
                    # Update average processing time
                    current_avg = self._metrics.avg_processing_time_ms
                    new_avg = (current_avg * (self._metrics.processed_count - 1) + processing_time) / self._metrics.processed_count
                    self._metrics.avg_processing_time_ms = new_avg
                
                # Update queue size and backpressure
                self._metrics.queue_size = self._input_queue.size()
                self._metrics.backpressure_active = self._input_queue.drop_rate() > 0.1  # 10% drop rate
                
                self._metrics.last_update_time = time.time()
                
            except Exception as e:
                logger.error(f"Error in {self.stage.value} worker: {e}")
    
    def _process_event(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Process a single event."""
        processor = self._processors.get(event.event_type)
        if processor:
            try:
                return processor(event)
            except Exception as e:
                logger.error(f"Error processing {event.event_type} in {self.stage.value}: {e}")
                return None
        return event
    
    def get_metrics(self) -> PipelineMetrics:
        """Get current metrics."""
        return self._metrics


class CollectorStage(DeviceProcessor):
    """Collector stage - I/O operations."""
    
    def __init__(self, max_workers: int = 2):
        super().__init__(PipelineStage.COLLECTOR, max_workers)
        
        # Register processors
        self.register_processor('smart_scan', self._process_smart_scan)
        self.register_processor('telemetry_sample', self._process_telemetry_sample)
        self.register_processor('device_discovery', self._process_device_discovery)
    
    def _process_smart_scan(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Process SMART scan event."""
        # Simulate SMART scan
        time.sleep(0.1)  # Simulate I/O time
        
        # Add scan result to event data
        event.data = event.data or {}
        event.data['scan_result'] = {'success': True, 'timestamp': time.time()}
        
        # Move to next stage
        event.stage = PipelineStage.NORMALIZER
        return event
    
    def _process_telemetry_sample(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Process telemetry sample event."""
        # Simulate telemetry collection
        time.sleep(0.05)  # Simulate I/O time
        
        # Add sample result to event data
        event.data = event.data or {}
        event.data['sample_result'] = {'success': True, 'timestamp': time.time()}
        
        # Move to next stage
        event.stage = PipelineStage.NORMALIZER
        return event
    
    def _process_device_discovery(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Process device discovery event."""
        # Simulate device discovery
        time.sleep(0.2)  # Simulate I/O time
        
        # Add discovery result to event data
        event.data = event.data or {}
        event.data['discovery_result'] = {'success': True, 'timestamp': time.time()}
        
        # Move to next stage
        event.stage = PipelineStage.NORMALIZER
        return event


class NormalizerStage(DeviceProcessor):
    """Normalizer stage - Data validation and normalization."""
    
    def __init__(self, max_workers: int = 4):
        super().__init__(PipelineStage.NORMALIZER, max_workers)
        
        # Register processors
        self.register_processor('smart_scan', self._normalize_smart_scan)
        self.register_processor('telemetry_sample', self._normalize_telemetry_sample)
        self.register_processor('device_discovery', self._normalize_device_discovery)
    
    def _normalize_smart_scan(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Normalize SMART scan data."""
        data = event.data or {}
        scan_result = data.get('scan_result', {})
        
        # Normalize data structure
        normalized = {
            'device_path': event.device_path,
            'scan_timestamp': scan_result.get('timestamp', time.time()),
            'success': scan_result.get('success', False),
            'smart_data': {},
            'validation_errors': []
        }
        
        event.data = normalized
        event.stage = PipelineStage.EVALUATOR
        return event
    
    def _normalize_telemetry_sample(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Normalize telemetry sample data."""
        data = event.data or {}
        sample_result = data.get('sample_result', {})
        
        # Normalize data structure
        normalized = {
            'device_path': event.device_path,
            'sample_timestamp': sample_result.get('timestamp', time.time()),
            'success': sample_result.get('success', False),
            'telemetry_data': {},
            'validation_errors': []
        }
        
        event.data = normalized
        event.stage = PipelineStage.EVALUATOR
        return event
    
    def _normalize_device_discovery(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Normalize device discovery data."""
        data = event.data or {}
        discovery_result = data.get('discovery_result', {})
        
        # Normalize data structure
        normalized = {
            'device_path': event.device_path,
            'discovery_timestamp': discovery_result.get('timestamp', time.time()),
            'success': discovery_result.get('success', False),
            'device_info': {},
            'validation_errors': []
        }
        
        event.data = normalized
        event.stage = PipelineStage.EVALUATOR
        return event


class EvaluatorStage(DeviceProcessor):
    """Evaluator stage - Risk assessment and feature extraction."""
    
    def __init__(self, max_workers: int = 4):
        super().__init__(PipelineStage.EVALUATOR, max_workers)
        
        # Register processors
        self.register_processor('smart_scan', self._evaluate_smart_scan)
        self.register_processor('telemetry_sample', self._evaluate_telemetry_sample)
        self.register_processor('device_discovery', self._evaluate_device_discovery)
    
    def _evaluate_smart_scan(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Evaluate SMART scan data."""
        data = event.data or {}
        
        # Simulate evaluation
        time.sleep(0.05)  # Simulate computation time
        
        evaluation = {
            'device_path': event.device_path,
            'evaluation_timestamp': time.time(),
            'risk_score': 0.1,  # Low risk
            'confidence': 0.9,
            'features': {}
        }
        
        event.data = evaluation
        event.stage = PipelineStage.UI_PROJECTION
        return event
    
    def _evaluate_telemetry_sample(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Evaluate telemetry sample data."""
        data = event.data or {}
        
        # Simulate evaluation
        time.sleep(0.02)  # Simulate computation time
        
        evaluation = {
            'device_path': event.device_path,
            'evaluation_timestamp': time.time(),
            'risk_score': 0.05,  # Very low risk
            'confidence': 0.8,
            'features': {}
        }
        
        event.data = evaluation
        event.stage = PipelineStage.UI_PROJECTION
        return event
    
    def _evaluate_device_discovery(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Evaluate device discovery data."""
        data = event.data or {}
        
        # Simulate evaluation
        time.sleep(0.03)  # Simulate computation time
        
        evaluation = {
            'device_path': event.device_path,
            'evaluation_timestamp': time.time(),
            'risk_score': 0.0,  # No risk
            'confidence': 1.0,
            'features': {}
        }
        
        event.data = evaluation
        event.stage = PipelineStage.UI_PROJECTION
        return event


class UIProjectionStage(DeviceProcessor):
    """UI projection stage - Batched UI updates."""
    
    def __init__(self, max_workers: int = 2, batch_size: int = 50, batch_timeout_ms: int = 200):
        super().__init__(PipelineStage.UI_PROJECTION, max_workers)
        self.batch_size = batch_size
        self.batch_timeout_ms = batch_timeout_ms
        self._batch_buffer: List[PipelineEvent] = []
        self._batch_lock = threading.Lock()
        self._last_batch_time = 0.0
        
        # Register processors
        self.register_processor('smart_scan', self._project_smart_scan)
        self.register_processor('telemetry_sample', self._project_telemetry_sample)
        self.register_processor('device_discovery', self._project_device_discovery)
    
    def _process_event(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Process event with batching."""
        with self._batch_lock:
            self._batch_buffer.append(event)
            
            # Check if batch is ready
            current_time = time.time()
            batch_ready = (
                len(self._batch_buffer) >= self.batch_size or
                current_time - self._last_batch_time > (self.batch_timeout_ms / 1000)
            )
            
            if batch_ready and self._batch_buffer:
                # Process batch
                batch_events = self._batch_buffer.copy()
                self._batch_buffer.clear()
                self._last_batch_time = current_time
                
                # Process batch
                processed_batch = self._process_batch(batch_events)

                # Return first event via the normal path; emit the rest
                # directly so no processed event is silently dropped.
                for extra in processed_batch[1:]:
                    if not self._output_queue.put(extra):
                        logger.warning(
                            "UI projection output queue full — dropping batched event for %s",
                            extra.device_path,
                        )
                return processed_batch[0] if processed_batch else None
        
        return None
    
    def _process_batch(self, events: List[PipelineEvent]) -> List[PipelineEvent]:
        """Process a batch of events."""
        processed_events = []
        
        for event in events:
            processor = self._processors.get(event.event_type)
            if processor:
                try:
                    processed = processor(event)
                    if processed:
                        processed_events.append(processed)
                except Exception as e:
                    logger.error(f"Error processing batch event {event.event_type}: {e}")
                    processed_events.append(event)  # Keep original event
        
        return processed_events
    
    def _project_smart_scan(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Project SMART scan to UI."""
        # Simulate UI projection
        time.sleep(0.01)  # Simulate UI update time
        
        # Add UI projection data
        event.data = event.data or {}
        event.data['ui_projection'] = {
            'update_type': 'smart_scan',
            'timestamp': time.time(),
            'requires_refresh': True
        }
        
        return event
    
    def _project_telemetry_sample(self, event: PipelineEvent) -> Optional[PipelineEvent]:
        """Project telemetry sample to UI."""
        # Simulate UI projection
        time.sleep(0.005)  # Simulate UI update time
        
        # Add UI projection data
        event.data = event.data or {}
        event.data['ui_projection'] = {
            'update_type': 'telemetry_sample',
            'timestamp': time.time(),
            'requires_refresh': True
        }
        
        return event
    
    _project_device_discovery = _project_telemetry_sample  # Same logic


class ScalabilityPipeline:
    """High-scale device processing pipeline."""
    
    def __init__(self, max_devices: int = 1000):
        self.max_devices = max_devices
        
        # Create pipeline stages
        self.collector = CollectorStage(max_workers=2)
        self.normalizer = NormalizerStage(max_workers=4)
        self.evaluator = EvaluatorStage(max_workers=4)
        self.ui_projection = UIProjectionStage(max_workers=2, batch_size=50, batch_timeout_ms=200)
        
        # Pipeline state
        self._running = False
        self._device_registry: Set[str] = set()
        self._active_devices: Set[str] = set()
        
        # Metrics
        self._total_events_processed = 0
        self._total_events_dropped = 0
        self._start_time = time.time()
        self._connection_threads: List[threading.Thread] = []
    
    def _connect_stages(self) -> None:
        """Connect pipeline stages."""
        # Connect collector to normalizer
        def collector_to_normalizer():
            while self._running:
                event = self.collector._output_queue.get(timeout=1.0)
                if event:
                    self.normalizer._input_queue.put(event)
        
        # Connect normalizer to evaluator
        def normalizer_to_evaluator():
            while self._running:
                event = self.normalizer._output_queue.get(timeout=1.0)
                if event:
                    self.evaluator._input_queue.put(event)
        
        # Connect evaluator to UI projection
        def evaluator_to_ui():
            while self._running:
                event = self.evaluator._output_queue.get(timeout=1.0)
                if event:
                    self.ui_projection._input_queue.put(event)
        
        # Build connection threads
        self._connection_threads = [
            threading.Thread(target=collector_to_normalizer, name="collector->normalizer"),
            threading.Thread(target=normalizer_to_evaluator, name="normalizer->evaluator"),
            threading.Thread(target=evaluator_to_ui, name="evaluator->ui_projection")
        ]
    
    def start(self) -> None:
        """Start the pipeline."""
        if self._running:
            return
        
        self._running = True
        self._start_time = time.time()

        # Start connection threads after _running is true.
        self._connect_stages()
        for thread in self._connection_threads:
            thread.daemon = True
            thread.start()
        
        # Start all stages
        self.collector.start()
        self.normalizer.start()
        self.evaluator.start()
        self.ui_projection.start()
        
        logger.info(f"Started scalability pipeline for {self.max_devices} devices")
    
    def stop(self) -> None:
        """Stop the pipeline."""
        if not self._running:
            return
        
        self._running = False
        
        # Stop all stages
        self.ui_projection.stop()
        self.evaluator.stop()
        self.normalizer.stop()
        self.collector.stop()
        
        # Wait for connection threads
        for thread in self._connection_threads:
            thread.join(timeout=5.0)
        
        logger.info("Stopped scalability pipeline")
    
    def submit_event(self, event: PipelineEvent) -> bool:
        """Submit event to pipeline."""
        if not self._running:
            return False
        
        # Check if device is registered
        if event.device_path not in self._device_registry:
            # Auto-register device
            self._device_registry.add(event.device_path)
        accepted = self.collector._input_queue.put(event)
        if accepted:
            self._total_events_processed += 1
            self._active_devices.add(event.device_path)
        else:
            self._total_events_dropped += 1
        return accepted
    
    def submit_device_discovery(self, device_path: str) -> bool:
        """Submit device discovery event."""
        event = PipelineEvent(
            device_path=device_path,
            stage=PipelineStage.COLLECTOR,
            event_type='device_discovery',
            priority=10  # High priority
        )
        return self.submit_event(event)
    
    def submit_smart_scan(self, device_path: str) -> bool:
        """Submit SMART scan event."""
        event = PipelineEvent(
            device_path=device_path,
            stage=PipelineStage.COLLECTOR,
            event_type='smart_scan',
            priority=5  # Medium priority
        )
        return self.submit_event(event)
    
    def submit_telemetry_sample(self, device_path: str) -> bool:
        """Submit telemetry sample event."""
        event = PipelineEvent(
            device_path=device_path,
            stage=PipelineStage.COLLECTOR,
            event_type='telemetry_sample',
            priority=1  # Low priority
        )
        return self.submit_event(event)
    
    def get_pipeline_metrics(self) -> Dict[str, PipelineMetrics]:
        """Get metrics for all pipeline stages."""
        return {
            'collector': self.collector.get_metrics(),
            'normalizer': self.normalizer.get_metrics(),
            'evaluator': self.evaluator.get_metrics(),
            'ui_projection': self.ui_projection.get_metrics()
        }
    
    def get_overall_metrics(self) -> Dict:
        """Get overall pipeline metrics."""
        stage_metrics = self.get_pipeline_metrics()
        
        # Calculate overall metrics
        total_processed = sum(m.processed_count for m in stage_metrics.values())
        total_dropped = sum(m.dropped_count for m in stage_metrics.values())
        total_queue_size = sum(m.queue_size for m in stage_metrics.values())
        avg_processing_time = sum(m.avg_processing_time_ms for m in stage_metrics.values()) / len(stage_metrics)
        
        # Calculate drop rate
        uptime = time.time() - self._start_time
        events_per_second = self._total_events_processed / uptime if uptime > 0 else 0
        drop_rate = total_dropped / (total_processed + total_dropped) if (total_processed + total_dropped) > 0 else 0
        
        return {
            'total_devices': len(self._device_registry),
            'active_devices': len(self._active_devices),
            'total_events_processed': self._total_events_processed,
            'total_events_dropped': self._total_events_dropped,
            'drop_rate': drop_rate,
            'events_per_second': events_per_second,
            'avg_processing_time_ms': avg_processing_time,
            'total_queue_size': total_queue_size,
            'stage_metrics': stage_metrics,
            'uptime_seconds': uptime
        }


# Global pipeline instance
_global_pipeline: Optional[ScalabilityPipeline] = None
_pipeline_lock = threading.Lock()


def get_global_pipeline() -> Optional[ScalabilityPipeline]:
    """Get the global scalability pipeline."""
    with _pipeline_lock:
        return _global_pipeline


def initialize_global_pipeline(max_devices: int = 1000) -> ScalabilityPipeline:
    """Initialize the global scalability pipeline."""
    with _pipeline_lock:
        global _global_pipeline
        _global_pipeline = ScalabilityPipeline(max_devices=max_devices)
        return _global_pipeline
