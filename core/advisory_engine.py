"""core/advisory_engine.py — Runtime advisory engine with MCP external path.

Implements internal and external advisory models without overriding
authoritative logic. Provides audit trail and confidence penalties.

Architecture:
- Internal advisory engine (rule-compatible)
- MCP external advisory integration
- Arbiter for conflict resolution
- Full audit trail with trace IDs
"""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
import time
import uuid
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class AdvisorySource(Enum):
    """Source of advisory recommendation."""
    INTERNAL = "internal"
    MCP_EXTERNAL = "mcp_external"
    UNKNOWN = "unknown"


@dataclass
class AdvisoryRecommendation:
    """Advisory recommendation from any source."""
    device_path: str
    source: AdvisorySource
    trace_id: str
    timestamp: float
    confidence: float  # 0-1, higher = more confident
    risk_score: float  # 0-1, higher = more concerning
    signals: Dict[str, float] = field(default_factory=dict)
    reasoning: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict:
        """Convert to dictionary for storage."""
        return {
            'device_path': self.device_path,
            'source': self.source.value,
            'trace_id': self.trace_id,
            'timestamp': self.timestamp,
            'confidence': self.confidence,
            'risk_score': self.risk_score,
            'signals': self.signals,
            'reasoning': self.reasoning,
            'metadata': self.metadata
        }


@dataclass
class AdvisoryDecision:
    """Final advisory decision after arbitration."""
    device_path: str
    trace_id: str
    timestamp: float
    final_score: float
    final_confidence: float
    sources_used: List[AdvisorySource] = field(default_factory=list)
    internal_recommendation: Optional[AdvisoryRecommendation] = None
    external_recommendations: List[AdvisoryRecommendation] = field(default_factory=list)
    arbitration_reasoning: str = ""
    confidence_penalty: float = 0.0  # Penalty for conflicting recommendations
    
    def to_dict(self) -> Dict:
        """Convert to dictionary for storage."""
        return {
            'device_path': self.device_path,
            'trace_id': self.trace_id,
            'timestamp': self.timestamp,
            'final_score': self.final_score,
            'final_confidence': self.final_confidence,
            'sources_used': [s.value for s in self.sources_used],
            'internal_recommendation': self.internal_recommendation.to_dict() if self.internal_recommendation else None,
            'external_recommendations': [r.to_dict() for r in self.external_recommendations],
            'arbitration_reasoning': self.arbitration_reasoning,
            'confidence_penalty': self.confidence_penalty
        }


class InternalAdvisoryEngine:
    """Internal advisory engine using rule-based logic."""
    
    def __init__(self):
        self._lock = threading.Lock()
        self._rules: Dict[str, callable] = {}
        self._rule_weights: Dict[str, float] = {}
        
        # Register default rules
        self._register_default_rules()

    @staticmethod
    def _as_dict(value: Any) -> Dict[str, Any]:
        return value if isinstance(value, dict) else {}
    
    def _register_default_rules(self) -> None:
        """Register default advisory rules."""
        self._rules['latency_p95_high'] = self._rule_latency_p95_high
        self._rules['thermal_variance_high'] = self._rule_thermal_variance_high
        self._rules['smart_trend_accelerating'] = self._rule_smart_trend_accelerating
        self._rules['reliability_degrading'] = self._rule_reliability_degrading
        
        # Set rule weights
        self._rule_weights.update({
            'latency_p95_high': 0.3,
            'thermal_variance_high': 0.25,
            'smart_trend_accelerating': 0.35,
            'reliability_degrading': 0.1
        })
    
    def _rule_latency_p95_high(self, features: Dict[str, Any]) -> Tuple[float, str]:
        """Rule: High P95 latency indicates performance issues."""
        latency_metrics = self._as_dict(features.get('latency_metrics', {}))
        p95_ms = latency_metrics.get('p95_ms', 0)
        
        if p95_ms > 1000:  # > 1 second
            return 0.8, f"P95 latency {p95_ms:.1f}ms exceeds 1000ms threshold"
        elif p95_ms > 500:  # > 500ms
            return 0.5, f"P95 latency {p95_ms:.1f}ms exceeds 500ms threshold"
        else:
            return 0.0, f"P95 latency {p95_ms:.1f}ms within normal range"
    
    def _rule_thermal_variance_high(self, features: Dict[str, Any]) -> Tuple[float, str]:
        """Rule: High thermal variance indicates instability."""
        thermal_metrics = self._as_dict(features.get('thermal_metrics', {}))
        variance_c = thermal_metrics.get('temp_variance_c', 0)
        
        if variance_c > 10:  # High variance
            return 0.6, f"Thermal variance {variance_c:.1f}°C exceeds 10°C threshold"
        elif variance_c > 5:  # Moderate variance
            return 0.3, f"Thermal variance {variance_c:.1f}°C exceeds 5°C threshold"
        else:
            return 0.0, f"Thermal variance {variance_c:.1f}°C within normal range"
    
    def _rule_smart_trend_accelerating(self, features: Dict[str, Any]) -> Tuple[float, str]:
        """Rule: Accelerating SMART trends indicate degradation."""
        smart_trends = self._as_dict(features.get('smart_trends', {}))
        
        accelerating_count = 0
        total_score = 0.0
        reasons = []
        
        for attr_id, trend in smart_trends.items():
            if not isinstance(trend, dict):
                continue
            velocity = trend.get('trend_velocity_per_day', 0)
            acceleration = trend.get('trend_acceleration', 0)
            confidence = trend.get('confidence', 0)
            
            if confidence > 0.5 and acceleration > 10:  # Accelerating degradation
                accelerating_count += 1
                total_score += min(1.0, acceleration / 50.0)  # Normalize acceleration
                reasons.append(f"SMART {attr_id} accelerating at {acceleration:.1f}/day²")
        
        if accelerating_count > 0:
            avg_score = total_score / accelerating_count
            return min(1.0, avg_score), "; ".join(reasons)
        else:
            return 0.0, "No accelerating SMART trends detected"
    
    def _rule_reliability_degrading(self, features: Dict[str, Any]) -> Tuple[float, str]:
        """Rule: Degrading reliability indicates issues."""
        reliability_metrics = self._as_dict(features.get('reliability_metrics', {}))
        timeout_rate = reliability_metrics.get('timeout_rate', 0)
        retry_rate = reliability_metrics.get('retry_rate', 0)
        error_rate = reliability_metrics.get('error_rate', 0)
        
        # Calculate composite reliability score
        reliability_score = 0.0
        reasons = []
        
        if timeout_rate > 1.0:  # > 1 timeout/minute
            reliability_score += 0.4
            reasons.append(f"High timeout rate {timeout_rate:.1f}/min")
        
        if retry_rate > 5.0:  # > 5 retries/minute
            reliability_score += 0.3
            reasons.append(f"High retry rate {retry_rate:.1f}/min")
        
        if error_rate > 2.0:  # > 2 errors/minute
            reliability_score += 0.3
            reasons.append(f"High error rate {error_rate:.1f}/min")
        
        if reliability_score > 0:
            return min(1.0, reliability_score), "; ".join(reasons)
        else:
            return 0.0, "Reliability metrics within normal range"
    
    def evaluate_device(self, device_path: str, features: Dict[str, Any]) -> AdvisoryRecommendation:
        """Evaluate device using internal rules."""
        trace_id = str(uuid.uuid4())
        timestamp = time.time()
        
        # Apply all rules
        rule_scores = {}
        rule_reasoning = {}
        total_weighted_score = 0.0
        total_weight = 0.0
        
        for rule_name, rule_func in self._rules.items():
            try:
                score, reasoning = rule_func(features)
                rule_scores[rule_name] = score
                rule_reasoning[rule_name] = reasoning
                
                weight = self._rule_weights.get(rule_name, 1.0)
                total_weighted_score += score * weight
                total_weight += weight
                
            except Exception as e:
                logger.error(f"Error in internal advisory rule {rule_name}: {e}")
                rule_scores[rule_name] = 0.0
                rule_reasoning[rule_name] = f"Rule error: {e}"
        
        reliability_metrics = self._as_dict(features.get('reliability_metrics', {}))
        retry_rate = float(reliability_metrics.get('retry_rate', 0.0) or 0.0)
        timeout_rate = float(reliability_metrics.get('timeout_rate', 0.0) or 0.0)
        error_rate = float(reliability_metrics.get('error_rate', 0.0) or 0.0)
        rule_scores['retry_rate_high'] = min(1.0, retry_rate / 10.0) if retry_rate > 5.0 else 0.0
        rule_scores['timeout_rate_high'] = min(1.0, timeout_rate / 5.0) if timeout_rate > 1.0 else 0.0
        rule_scores['error_rate_high'] = min(1.0, error_rate / 5.0) if error_rate > 2.0 else 0.0

        # Calculate final score and confidence
        final_score = total_weighted_score / total_weight if total_weight > 0 else 0.0
        
        # Confidence based on rule agreement
        has_usable_input = any(
            isinstance(features.get(k), dict) and bool(features.get(k))
            for k in ("latency_metrics", "reliability_metrics", "thermal_metrics", "smart_trends")
        )
        if len(rule_scores) > 0 and any(v > 0 for v in rule_scores.values()):
            scores = list(rule_scores.values())
            confidence = 1.0 - (max(scores) - min(scores))  # Lower variance = higher confidence
        elif has_usable_input:
            confidence = 0.5
        else:
            confidence = 0.0
        
        # Combine reasoning
        combined_reasoning = "; ".join([f"{name}: {reason}" for name, reason in rule_reasoning.items()])
        
        return AdvisoryRecommendation(
            device_path=device_path,
            source=AdvisorySource.INTERNAL,
            trace_id=trace_id,
            timestamp=timestamp,
            confidence=confidence,
            risk_score=final_score,
            signals=rule_scores,
            reasoning=combined_reasoning,
            metadata={
                'rules_applied': list(rule_scores.keys()),
                'rule_weights': self._rule_weights.copy()
            }
        )


class MCPExternalAdvisoryEngine:
    """External advisory engine using MCP tools."""
    
    def __init__(self):
        self._lock = threading.Lock()
        self._mcp_tools: List[str] = []
        self._tool_confidence: Dict[str, float] = {}
        
        # Available MCP tools (would be discovered dynamically)
        self._mcp_tools = [
            'mcp_analyze_device_health',
            'mcp_predict_failure_risk',
            'mcp_evaluate_performance_trends'
        ]
        
        self._tool_confidence.update({
            'mcp_analyze_device_health': 0.7,
            'mcp_predict_failure_risk': 0.6,
            'mcp_evaluate_performance_trends': 0.5
        })
    
    @staticmethod
    def _has_usable_signal_input(features: Dict[str, Any]) -> bool:
        if not isinstance(features, dict):
            return False
        for key in ("latency_metrics", "reliability_metrics", "thermal_metrics"):
            block = features.get(key)
            if isinstance(block, dict) and bool(block):
                return True
        smart_trends = features.get("smart_trends")
        if isinstance(smart_trends, dict):
            for trend in smart_trends.values():
                if isinstance(trend, dict) and bool(trend):
                    return True
        return False

    def evaluate_device(self, device_path: str, features: Dict[str, Any]) -> List[AdvisoryRecommendation]:
        """Evaluate device using external MCP tools."""
        if not self._has_usable_signal_input(features):
            return []
        recommendations = []
        
        for tool_name in self._mcp_tools:
            try:
                # Simulate MCP tool call
                recommendation = self._call_mcp_tool(tool_name, device_path, features)
                if recommendation:
                    recommendations.append(recommendation)
            except Exception as e:
                logger.error(f"Error calling MCP tool {tool_name}: {e}")
        
        return recommendations
    
    def _call_mcp_tool(self, tool_name: str, device_path: str, features: Dict[str, Any]) -> Optional[AdvisoryRecommendation]:
        """Simulate calling an MCP tool."""
        # In real implementation, this would call the actual MCP tool
        # For now, simulate with mock responses
        
        trace_id = str(uuid.uuid4())
        timestamp = time.time()
        base_confidence = self._tool_confidence.get(tool_name, 0.5)
        
        # Simulate different tool behaviors
        # crc32, а не hash(): hash() строк разный в каждом запуске Python
        stable_hash = zlib.crc32(device_path.encode())
        if tool_name == 'mcp_analyze_device_health':
            # Simulate health analysis
            risk_score = 0.2 + (stable_hash % 100) / 200.0  # 0.2-0.7 range
            reasoning = f"MCP health analysis indicates {risk_score:.2f} risk score"
            signals = {'health_score': 1.0 - risk_score, 'anomaly_detected': risk_score > 0.5}
            
        elif tool_name == 'mcp_predict_failure_risk':
            # Simulate failure prediction
            risk_score = 0.1 + (stable_hash % 150) / 300.0  # 0.1-0.6 range
            reasoning = f"MCP failure prediction indicates {risk_score:.2f} failure probability"
            signals = {'failure_probability': risk_score, 'time_to_failure_days': 30 + int(risk_score * 365)}
            
        elif tool_name == 'mcp_evaluate_performance_trends':
            # Simulate performance trend analysis
            risk_score = 0.15 + (stable_hash % 120) / 240.0  # 0.15-0.65 range
            reasoning = f"MCP performance analysis indicates {risk_score:.2f} performance risk"
            signals = {'performance_degradation': risk_score, 'trend_slope': -0.1 - risk_score * 0.5}
            
        else:
            return None
        
        return AdvisoryRecommendation(
            device_path=device_path,
            source=AdvisorySource.MCP_EXTERNAL,
            trace_id=trace_id,
            timestamp=timestamp,
            confidence=base_confidence,
            risk_score=risk_score,
            signals=signals,
            reasoning=reasoning,
            metadata={
                'mcp_tool': tool_name,
                'tool_confidence': base_confidence
            }
        )


class AdvisoryArbiter:
    """Arbiter for resolving conflicts between advisory sources."""
    
    def __init__(self):
        self._lock = threading.Lock()
        self._arbitration_rules: Dict[str, callable] = {}
        
        # Register arbitration rules
        self._register_arbitration_rules()
    
    def _register_arbitration_rules(self) -> None:
        """Register arbitration rules."""
        self._arbitration_rules['confidence_weighted'] = self._arbitrate_confidence_weighted
        self._arbitration_rules['internal_priority'] = self._arbitrate_internal_priority
        self._arbitration_rules['consensus'] = self._arbitrate_consensus
    
    def _arbitrate_confidence_weighted(self, internal: Optional[AdvisoryRecommendation], 
                                     externals: List[AdvisoryRecommendation]) -> Tuple[float, float, str]:
        """Arbitrate using confidence-weighted averaging."""
        all_recommendations = []
        if internal:
            all_recommendations.append(internal)
        all_recommendations.extend(externals)
        
        if not all_recommendations:
            return 0.0, 0.0, "No recommendations available"
        
        # Weight by confidence
        total_weight = sum(rec.confidence for rec in all_recommendations)
        if total_weight == 0:
            return 0.0, 0.0, "All recommendations have zero confidence"
        
        weighted_score = sum(rec.risk_score * rec.confidence for rec in all_recommendations) / total_weight
        avg_confidence = total_weight / len(all_recommendations)
        
        # Calculate confidence penalty for variance
        scores = [rec.risk_score for rec in all_recommendations]
        if len(scores) > 1:
            variance = max(scores) - min(scores)
            confidence_penalty = min(0.5, variance / 2.0)  # Max 50% penalty
        else:
            confidence_penalty = 0.0
        
        reasoning = f"Confidence-weighted average of {len(all_recommendations)} recommendations"
        
        return weighted_score, avg_confidence - confidence_penalty, reasoning
    
    def _arbitrate_internal_priority(self, internal: Optional[AdvisoryRecommendation], 
                                    externals: List[AdvisoryRecommendation]) -> Tuple[float, float, str]:
        """Arbitrate with internal priority."""
        if internal:
            # Internal takes priority, but consider externals for confidence
            all_confidences = [internal.confidence] + [ext.confidence for ext in externals]
            avg_confidence = sum(all_confidences) / len(all_confidences)
            
            # Small penalty if externals disagree significantly
            if externals:
                external_scores = [ext.risk_score for ext in externals]
                if external_scores:
                    max_diff = max(abs(internal.risk_score - score) for score in external_scores)
                    confidence_penalty = min(0.3, max_diff / 2.0)
                else:
                    confidence_penalty = 0.0
            else:
                confidence_penalty = 0.0
            
            reasoning = f"Internal recommendation prioritized (confidence: {internal.confidence:.2f})"
            return internal.risk_score, internal.confidence - confidence_penalty, reasoning
        else:
            # No internal recommendation, use externals
            if externals:
                avg_score = sum(ext.risk_score for ext in externals) / len(externals)
                avg_confidence = sum(ext.confidence for ext in externals) / len(externals)
                reasoning = f"External recommendations only (avg confidence: {avg_confidence:.2f})"
                return avg_score, avg_confidence, reasoning
            else:
                return 0.0, 0.0, "No recommendations available"
    
    def _arbitrate_consensus(self, internal: Optional[AdvisoryRecommendation], 
                           externals: List[AdvisoryRecommendation]) -> Tuple[float, float, str]:
        """Arbitrate using consensus approach."""
        all_recommendations = []
        if internal:
            all_recommendations.append(internal)
        all_recommendations.extend(externals)
        
        if not all_recommendations:
            return 0.0, 0.0, "No recommendations available"
        
        scores = [rec.risk_score for rec in all_recommendations]
        
        # Calculate consensus score (median)
        sorted_scores = sorted(scores)
        if len(sorted_scores) % 2 == 1:
            consensus_score = sorted_scores[len(sorted_scores) // 2]
        else:
            consensus_score = (sorted_scores[len(sorted_scores) // 2 - 1] + sorted_scores[len(sorted_scores) // 2]) / 2
        
        # Confidence based on agreement
        variance = max(scores) - min(scores)
        consensus_confidence = max(0.0, 1.0 - variance)  # Lower variance = higher confidence
        
        reasoning = f"Consensus score {consensus_score:.2f} from {len(all_recommendations)} recommendations"
        
        return consensus_score, consensus_confidence, reasoning
    
    def arbitrate(self, internal: Optional[AdvisoryRecommendation], 
                 externals: List[AdvisoryRecommendation]) -> AdvisoryDecision:
        """Arbitrate between internal and external recommendations."""
        trace_id = str(uuid.uuid4())
        timestamp = time.time()
        
        # Apply arbitration rules
        final_score = 0.0
        final_confidence = 0.0
        arbitration_reasoning = ""
        
        # Use confidence-weighted arbitration as default
        final_score, final_confidence, arbitration_reasoning = self._arbitrate_confidence_weighted(internal, externals)
        
        # Track sources used
        sources_used = []
        if internal:
            sources_used.append(AdvisorySource.INTERNAL)
        for external in externals:
            if external.source not in sources_used:
                sources_used.append(external.source)
        
        # Calculate confidence penalty
        confidence_penalty = 0.0
        if internal and externals:
            internal_score = internal.risk_score
            external_scores = [ext.risk_score for ext in externals]
            if external_scores:
                max_diff = max(abs(internal_score - score) for score in external_scores)
                confidence_penalty = min(0.5, max_diff / 2.0)
        
        final_confidence = max(0.0, final_confidence - confidence_penalty)
        
        return AdvisoryDecision(
            device_path=internal.device_path if internal else externals[0].device_path,
            trace_id=trace_id,
            timestamp=timestamp,
            final_score=final_score,
            final_confidence=final_confidence,
            sources_used=sources_used,
            internal_recommendation=internal,
            external_recommendations=externals,
            arbitration_reasoning=arbitration_reasoning,
            confidence_penalty=confidence_penalty
        )


class AdvisoryEngine:
    """Main advisory engine coordinating internal and external sources."""
    
    def __init__(self):
        self._lock = threading.Lock()
        self._internal_engine = InternalAdvisoryEngine()
        self._external_engine = MCPExternalAdvisoryEngine()
        self._arbiter = AdvisoryArbiter()
        
        # Decision history
        self._decision_history: Dict[str, List[AdvisoryDecision]] = defaultdict(list)
        self._max_history = 100
    
    def evaluate_device(self, device_path: str, features: Dict[str, Any]) -> AdvisoryDecision:
        """Evaluate device using all available advisory sources."""
        with self._lock:
            # Get internal recommendation
            internal_rec = self._internal_engine.evaluate_device(device_path, features)
            
            # Get external recommendations
            try:
                external_recs = self._external_engine.evaluate_device(device_path, features)
            except Exception as e:
                logger.error("External advisory evaluation failed for %s: %s", device_path, e)
                external_recs = []

            # Arbitrate between sources
            try:
                decision = self._arbiter.arbitrate(internal_rec, external_recs)
            except Exception as e:
                logger.error("Advisory arbitration failed for %s: %s", device_path, e)
                decision = AdvisoryDecision(
                    device_path=device_path,
                    trace_id=str(uuid.uuid4()),
                    timestamp=time.time(),
                    final_score=internal_rec.risk_score,
                    final_confidence=internal_rec.confidence,
                    sources_used=[AdvisorySource.INTERNAL],
                    internal_recommendation=internal_rec,
                    external_recommendations=[],
                    arbitration_reasoning=f"Fallback to internal due to arbitration error: {e}",
                    confidence_penalty=0.0,
                )
            
            # Store decision in history
            self._decision_history[device_path].append(decision)
            if len(self._decision_history[device_path]) > self._max_history:
                self._decision_history[device_path].pop(0)
            
            return decision
    
    def get_device_history(self, device_path: str, limit: int = 10) -> List[AdvisoryDecision]:
        """Get advisory decision history for device."""
        with self._lock:
            history = self._decision_history.get(device_path, [])
            return list(reversed(history[-limit:])) if history else []
    
    def get_engine_summary(self) -> Dict:
        """Get summary of advisory engine state."""
        with self._lock:
            total_decisions = sum(len(history) for history in self._decision_history.values())
            
            # Count sources used
            source_counts = {source.value: 0 for source in AdvisorySource}
            for history in self._decision_history.values():
                for decision in history:
                    for source in decision.sources_used:
                        source_counts[source.value] += 1
            
            # Calculate average confidence
            all_confidences = []
            for history in self._decision_history.values():
                for decision in history:
                    all_confidences.append(decision.final_confidence)
            
            avg_confidence = sum(all_confidences) / len(all_confidences) if all_confidences else 0.0
            
            return {
                'total_decisions': total_decisions,
                'devices_tracked': len(self._decision_history),
                'source_distribution': source_counts,
                'average_confidence': avg_confidence,
                'internal_rules': len(self._internal_engine._rules),
                'external_tools': len(self._external_engine._mcp_tools)
            }


# Global advisory engine instance
_global_advisory_engine: Optional[AdvisoryEngine] = None
_advisory_lock = threading.Lock()


def get_global_advisory_engine() -> Optional[AdvisoryEngine]:
    """Get the global advisory engine instance."""
    with _advisory_lock:
        return _global_advisory_engine


def initialize_global_advisory_engine() -> AdvisoryEngine:
    """Initialize the global advisory engine."""
    with _advisory_lock:
        global _global_advisory_engine
        _global_advisory_engine = AdvisoryEngine()
        return _global_advisory_engine
