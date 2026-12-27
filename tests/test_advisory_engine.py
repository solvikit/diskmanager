"""tests/test_advisory_engine.py — Unit tests for AdvisoryEngine.

Tests internal/external advisory models, arbitration, audit trail,
and MCP integration without overriding authoritative logic.
"""

import unittest
import time
from unittest.mock import Mock, patch
from pathlib import Path

# Import the module under test
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.advisory_engine import (
    AdvisoryEngine,
    AdvisoryRecommendation,
    AdvisoryDecision,
    AdvisorySource,
    InternalAdvisoryEngine,
    MCPExternalAdvisoryEngine,
    AdvisoryArbiter,
    initialize_global_advisory_engine,
    get_global_advisory_engine
)


class TestInternalAdvisoryEngine(unittest.TestCase):
    """Test internal advisory engine with rule-based logic."""
    
    def setUp(self):
        """Set up test environment."""
        self.engine = InternalAdvisoryEngine()
        self.test_device = "/dev/sda"
    
    def test_latency_p95_high_rule(self):
        """Test latency P95 high rule."""
        # High P95 latency
        features = {
            'latency_metrics': {
                'p95_ms': 1500,  # > 1000ms threshold
                'sample_count': 100
            }
        }
        
        score, reasoning = self.engine._rule_latency_p95_high(features)
        
        self.assertGreater(score, 0.7)  # High score for > 1000ms
        self.assertIn("1500.0ms", reasoning)
        self.assertIn("exceeds 1000ms", reasoning)
    
    def test_latency_p95_moderate_rule(self):
        """Test latency P95 moderate rule."""
        # Moderate P95 latency
        features = {
            'latency_metrics': {
                'p95_ms': 750,  # > 500ms but < 1000ms
                'sample_count': 100
            }
        }
        
        score, reasoning = self.engine._rule_latency_p95_high(features)
        
        self.assertGreater(score, 0.3)  # Moderate score for > 500ms
        self.assertLess(score, 0.8)  # But less than high threshold
        self.assertIn("750.0ms", reasoning)
        self.assertIn("exceeds 500ms", reasoning)
    
    def test_latency_p95_normal_rule(self):
        """Test latency P95 normal rule."""
        # Normal P95 latency
        features = {
            'latency_metrics': {
                'p95_ms': 200,  # < 500ms
                'sample_count': 100
            }
        }
        
        score, reasoning = self.engine._rule_latency_p95_high(features)
        
        self.assertEqual(score, 0.0)  # No score for normal latency
        self.assertIn("within normal range", reasoning)
    
    def test_thermal_variance_high_rule(self):
        """Test thermal variance high rule."""
        # High thermal variance
        features = {
            'thermal_metrics': {
                'temp_variance_c': 15.0,  # > 10°C threshold
                'current_temp_c': 45.0
            }
        }
        
        score, reasoning = self.engine._rule_thermal_variance_high(features)
        
        self.assertGreater(score, 0.5)  # High score for > 10°C variance
        self.assertIn("15.0°C", reasoning)
        self.assertIn("exceeds 10°C", reasoning)
    
    def test_smart_trend_accelerating_rule(self):
        """Test SMART trend accelerating rule."""
        # Accelerating SMART trend
        features = {
            'smart_trends': {
                5: {  # Reallocated sectors
                    'trend_velocity_per_day': 50.0,
                    'trend_acceleration': 25.0,  # > 10 threshold
                    'confidence': 0.8
                }
            }
        }
        
        score, reasoning = self.engine._rule_smart_trend_accelerating(features)
        
        self.assertGreater(score, 0.0)  # Should trigger for accelerating trend
        self.assertIn("accelerating", reasoning)
        self.assertIn("25.0", reasoning)
    
    def test_reliability_degrading_rule(self):
        """Test reliability degrading rule."""
        # Degrading reliability
        features = {
            'reliability_metrics': {
                'timeout_rate': 2.0,  # > 1/min
                'retry_rate': 8.0,     # > 5/min
                'error_rate': 3.0      # > 2/min
            }
        }
        
        score, reasoning = self.engine._rule_reliability_degrading(features)
        
        self.assertGreater(score, 0.0)  # Should trigger for degrading reliability
        self.assertIn("timeout rate", reasoning)
        self.assertIn("retry rate", reasoning)
        self.assertIn("error rate", reasoning)
    
    def test_device_evaluation(self):
        """Test complete device evaluation."""
        # Set up problematic device features
        features = {
            'latency_metrics': {
                'p95_ms': 1200.0,
                'sample_count': 100
            },
            'thermal_metrics': {
                'temp_variance_c': 12.0,
                'current_temp_c': 65.0
            },
            'reliability_metrics': {
                'timeout_rate': 2.0,
                'retry_rate': 8.0,
                'error_rate': 1.0
            },
            'smart_trends': {
                5: {
                    'trend_velocity_per_day': 30.0,
                    'trend_acceleration': 5.0,
                    'confidence': 0.6
                }
            }
        }
        
        recommendation = self.engine.evaluate_device(self.test_device, features)
        
        self.assertIsInstance(recommendation, AdvisoryRecommendation)
        self.assertEqual(recommendation.device_path, self.test_device)
        self.assertEqual(recommendation.source, AdvisorySource.INTERNAL)
        self.assertGreater(recommendation.confidence, 0.0)
        self.assertGreater(recommendation.risk_score, 0.0)
        self.assertIn('latency_p95_high', recommendation.signals)
        self.assertIn('thermal_variance_high', recommendation.signals)
        self.assertIn('retry_rate_high', recommendation.signals)


class TestMCPExternalAdvisoryEngine(unittest.TestCase):
    """Test MCP external advisory engine."""
    
    def setUp(self):
        """Set up test environment."""
        self.engine = MCPExternalAdvisoryEngine()
        self.test_device = "/dev/sda"
    
    def test_device_evaluation(self):
        """Test device evaluation with external tools."""
        features = {
            'latency_metrics': {'p95_ms': 100.0},
            'thermal_metrics': {'current_temp_c': 40.0}
        }
        
        recommendations = self.engine.evaluate_device(self.test_device, features)
        
        self.assertIsInstance(recommendations, list)
        self.assertGreater(len(recommendations), 0)
        
        # Check each recommendation
        for rec in recommendations:
            self.assertIsInstance(rec, AdvisoryRecommendation)
            self.assertEqual(rec.device_path, self.test_device)
            self.assertEqual(rec.source, AdvisorySource.MCP_EXTERNAL)
            self.assertGreater(rec.confidence, 0.0)
            self.assertLessEqual(rec.confidence, 1.0)
            self.assertGreaterEqual(rec.risk_score, 0.0)
            self.assertLessEqual(rec.risk_score, 1.0)
            self.assertIn('mcp_tool', rec.metadata)
    
    def test_mcp_tools_confidence(self):
        """Test MCP tools confidence mapping."""
        self.assertIn('mcp_analyze_device_health', self.engine._mcp_tools)
        self.assertIn('mcp_predict_failure_risk', self.engine._mcp_tools)
        self.assertIn('mcp_evaluate_performance_trends', self.engine._mcp_tools)
        
        # Check confidence values
        self.assertIn('mcp_analyze_device_health', self.engine._tool_confidence)
        self.assertIn('mcp_predict_failure_risk', self.engine._tool_confidence)
        self.assertIn('mcp_evaluate_performance_trends', self.engine._tool_confidence)
        
        # Confidence should be between 0 and 1
        for confidence in self.engine._tool_confidence.values():
            self.assertGreaterEqual(confidence, 0.0)
            self.assertLessEqual(confidence, 1.0)


class TestAdvisoryArbiter(unittest.TestCase):
    """Test advisory arbitration between sources."""
    
    def setUp(self):
        """Set up test environment."""
        self.arbiter = AdvisoryArbiter()
        self.test_device = "/dev/sda"
    
    def test_confidence_weighted_arbitration(self):
        """Test confidence-weighted arbitration."""
        # Create internal recommendation
        internal = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.INTERNAL,
            trace_id="internal-123",
            timestamp=time.time(),
            confidence=0.8,
            risk_score=0.6,
            signals={'latency': 0.7}
        )
        
        # Create external recommendations
        external1 = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.MCP_EXTERNAL,
            trace_id="external-123",
            timestamp=time.time(),
            confidence=0.6,
            risk_score=0.4,
            signals={'thermal': 0.5}
        )
        
        external2 = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.MCP_EXTERNAL,
            trace_id="external-456",
            timestamp=time.time(),
            confidence=0.4,
            risk_score=0.8,
            signals={'smart': 0.9}
        )
        
        # Arbitrate
        decision = self.arbiter.arbitrate(internal, [external1, external2])
        
        self.assertIsInstance(decision, AdvisoryDecision)
        self.assertEqual(decision.device_path, self.test_device)
        self.assertIn(AdvisorySource.INTERNAL, decision.sources_used)
        self.assertIn(AdvisorySource.MCP_EXTERNAL, decision.sources_used)
        self.assertGreater(decision.final_confidence, 0.0)
        self.assertLessEqual(decision.final_confidence, 1.0)
        
        # Should use confidence-weighted averaging
        expected_score = (0.6 * 0.8 + 0.4 * 0.6 + 0.8 * 0.4) / (0.8 + 0.6 + 0.4)
        self.assertAlmostEqual(decision.final_score, expected_score, places=2)
    
    def test_internal_priority_arbitration(self):
        """Test internal priority arbitration."""
        # Create internal recommendation
        internal = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.INTERNAL,
            trace_id="internal-123",
            timestamp=time.time(),
            confidence=0.7,
            risk_score=0.5,
            signals={'latency': 0.6}
        )
        
        # Create conflicting external recommendation
        external = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.MCP_EXTERNAL,
            trace_id="external-123",
            timestamp=time.time(),
            confidence=0.9,
            risk_score=0.9,  # Much higher than internal
            signals={'thermal': 0.8}
        )
        
        # Arbitrate with internal priority
        decision = self.arbiter._arbitrate_internal_priority(internal, [external])
        
        # Internal should take priority
        self.assertEqual(decision[0], internal.risk_score)  # Final score
        self.assertIn("Internal recommendation prioritized", decision[2])  # Reasoning
    
    def test_consensus_arbitration(self):
        """Test consensus arbitration."""
        # Create recommendations with similar scores
        recommendations = [
            AdvisoryRecommendation(
                device_path=self.test_device,
                source=AdvisorySource.INTERNAL,
                trace_id=f"rec-{i}",
                timestamp=time.time(),
                confidence=0.7,
                risk_score=0.5 + i * 0.1,  # 0.5, 0.6, 0.7
                signals={}
            )
            for i in range(3)
        ]
        
        # Arbitrate with consensus
        decision = self.arbiter._arbitrate_consensus(recommendations[0], recommendations[1:])
        
        # Should return median score (0.6)
        self.assertEqual(decision[0], 0.6)
        self.assertIn("consensus", decision[2].lower())
    
    def test_confidence_penalty_calculation(self):
        """Test confidence penalty for conflicting recommendations."""
        # Create conflicting recommendations
        internal = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.INTERNAL,
            trace_id="internal-123",
            timestamp=time.time(),
            confidence=0.8,
            risk_score=0.2,  # Low risk
            signals={}
        )
        
        external = AdvisoryRecommendation(
            device_path=self.test_device,
            source=AdvisorySource.MCP_EXTERNAL,
            trace_id="external-123",
            timestamp=time.time(),
            confidence=0.8,
            risk_score=0.8,  # High risk - big conflict
            signals={}
        )
        
        # Arbitrate
        decision = self.arbiter.arbitrate(internal, [external])
        
        # Should have confidence penalty due to conflict
        self.assertGreater(decision.confidence_penalty, 0.0)
        self.assertLessEqual(decision.confidence_penalty, 0.5)  # Max 50% penalty


class TestAdvisoryEngine(unittest.TestCase):
    """Test complete advisory engine coordination."""
    
    def setUp(self):
        """Set up test environment."""
        self.engine = AdvisoryEngine()
        self.test_device = "/dev/sda"
    
    def test_complete_evaluation(self):
        """Test complete device evaluation with all sources."""
        # Set up device features
        features = {
            'latency_metrics': {
                'p95_ms': 800.0,
                'sample_count': 100
            },
            'thermal_metrics': {
                'temp_variance_c': 8.0,
                'current_temp_c': 45.0
            },
            'reliability_metrics': {
                'timeout_rate': 1.5,
                'retry_rate': 3.0,
                'error_rate': 0.5
            }
        }
        
        # Evaluate device
        decision = self.engine.evaluate_device(self.test_device, features)
        
        self.assertIsInstance(decision, AdvisoryDecision)
        self.assertEqual(decision.device_path, self.test_device)
        self.assertIsNotNone(decision.trace_id)
        self.assertGreater(decision.final_confidence, 0.0)
        self.assertLessEqual(decision.final_confidence, 1.0)
        self.assertGreaterEqual(decision.final_score, 0.0)
        self.assertLessEqual(decision.final_score, 1.0)
        
        # Should use both internal and external sources
        self.assertIn(AdvisorySource.INTERNAL, decision.sources_used)
        self.assertIn(AdvisorySource.MCP_EXTERNAL, decision.sources_used)
        
        # Should have both internal and external recommendations
        self.assertIsNotNone(decision.internal_recommendation)
        self.assertGreater(len(decision.external_recommendations), 0)
    
    def test_decision_history(self):
        """Test decision history tracking."""
        features = {'latency_metrics': {'p95_ms': 100.0}}
        
        # Make multiple evaluations
        for i in range(5):
            decision = self.engine.evaluate_device(self.test_device, features)
            time.sleep(0.01)  # Small delay to ensure different timestamps
        
        # Get history
        history = self.engine.get_device_history(self.test_device, limit=3)
        
        self.assertEqual(len(history), 3)
        self.assertEqual(history[0].device_path, self.test_device)
        
        # Should be ordered by timestamp (most recent first)
        for i in range(len(history) - 1):
            self.assertGreaterEqual(history[i].timestamp, history[i + 1].timestamp)
    
    def test_engine_summary(self):
        """Test engine summary statistics."""
        # Evaluate multiple devices
        devices = ["/dev/sda", "/dev/sdb", "/dev/sdc"]
        features = {'latency_metrics': {'p95_ms': 100.0}}
        
        for device in devices:
            self.engine.evaluate_device(device, features)
        
        # Get summary
        summary = self.engine.get_engine_summary()
        
        self.assertIn('total_decisions', summary)
        self.assertIn('devices_tracked', summary)
        self.assertIn('source_distribution', summary)
        self.assertIn('average_confidence', summary)
        self.assertIn('internal_rules', summary)
        self.assertIn('external_tools', summary)
        
        self.assertEqual(summary['devices_tracked'], 3)
        self.assertEqual(summary['total_decisions'], 3)
        self.assertGreater(summary['average_confidence'], 0.0)
    
    def test_concurrent_evaluations(self):
        """Test concurrent device evaluations."""
        import threading
        
        def evaluate_device(device_id):
            features = {'latency_metrics': {'p95_ms': 100.0}}
            device_path = f"/dev/sd{device_id}"
            return self.engine.evaluate_device(device_path, features)
        
        # Create multiple threads
        threads = []
        results = []
        
        def thread_func(device_id):
            result = evaluate_device(device_id)
            results.append(result)
        
        # Start threads
        for i in range(5):
            thread = threading.Thread(target=thread_func, args=(i,))
            threads.append(thread)
            thread.start()
        
        # Wait for completion
        for thread in threads:
            thread.join()
        
        # Check results
        self.assertEqual(len(results), 5)
        for result in results:
            self.assertIsInstance(result, AdvisoryDecision)
            self.assertIsNotNone(result.trace_id)
    
    def test_global_advisory_engine(self):
        """Test global advisory engine initialization and access."""
        # Initialize global engine
        global_engine = initialize_global_advisory_engine()
        
        self.assertIsNotNone(global_engine)
        self.assertIsInstance(global_engine, AdvisoryEngine)
        
        # Access global engine
        accessed_engine = get_global_advisory_engine()
        self.assertIs(global_engine, accessed_engine)
        
        # Test evaluation with global engine
        features = {'latency_metrics': {'p95_ms': 100.0}}
        decision = global_engine.evaluate_device("/dev/test", features)
        
        self.assertIsInstance(decision, AdvisoryDecision)


class TestAdvisoryEngineEdgeCases(unittest.TestCase):
    """Test edge cases and error handling."""
    
    def setUp(self):
        """Set up test environment."""
        self.engine = AdvisoryEngine()
        self.test_device = "/dev/sda"
    
    def test_empty_features_evaluation(self):
        """Test evaluation with empty features."""
        decision = self.engine.evaluate_device(self.test_device, {})
        
        self.assertIsInstance(decision, AdvisoryDecision)
        self.assertEqual(decision.device_path, self.test_device)
        self.assertEqual(decision.final_score, 0.0)  # No risk with no data
        self.assertEqual(decision.final_confidence, 0.0)  # No confidence with no data
    
    def test_malformed_features_evaluation(self):
        """Test evaluation with malformed features."""
        malformed_features = {
            'latency_metrics': 'not_a_dict',  # Should be dict
            'thermal_metrics': None,           # Should be dict
            'smart_trends': {'key': 'value'}   # Missing required fields
        }
        
        # Should not crash
        decision = self.engine.evaluate_device(self.test_device, malformed_features)
        
        self.assertIsInstance(decision, AdvisoryDecision)
        self.assertEqual(decision.final_score, 0.0)  # Should default to safe
    
    def test_external_engine_failure(self):
        """Test handling of external engine failures."""
        # Mock external engine to raise exception
        with patch.object(self.engine._external_engine, 'evaluate_device') as mock_eval:
            mock_eval.side_effect = Exception("External engine failure")
            
            features = {'latency_metrics': {'p95_ms': 100.0}}
            decision = self.engine.evaluate_device(self.test_device, features)
            
            # Should still work with internal engine only
            self.assertIsInstance(decision, AdvisoryDecision)
            self.assertIsNotNone(decision.internal_recommendation)
            self.assertEqual(len(decision.external_recommendations), 0)
    
    def test_arbiter_failure(self):
        """Test handling of arbiter failures."""
        # Mock arbiter to raise exception
        with patch.object(self.engine._arbiter, 'arbitrate') as mock_arbiter:
            mock_arbiter.side_effect = Exception("Arbiter failure")
            
            features = {'latency_metrics': {'p95_ms': 100.0}}
            decision = self.engine.evaluate_device(self.test_device, features)
            
            # Should not crash, but may have limited functionality
            self.assertIsInstance(decision, AdvisoryDecision)
    
    def test_trace_id_uniqueness(self):
        """Test that trace IDs are unique."""
        features = {'latency_metrics': {'p95_ms': 100.0}}
        
        # Make multiple evaluations
        decisions = []
        for i in range(10):
            decision = self.engine.evaluate_device(self.test_device, features)
            decisions.append(decision)
        
        # All trace IDs should be unique
        trace_ids = [decision.trace_id for decision in decisions]
        self.assertEqual(len(trace_ids), len(set(trace_ids)))  # No duplicates


if __name__ == '__main__':
    unittest.main()
