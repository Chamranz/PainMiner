"""Evidence-backed scoring (M4)."""

from painminer.score.calibrate import load_active_weights, recalibrate
from painminer.score.evidence import EvidenceCheck, verify_evidence
from painminer.score.factors import FactorScore, compute_factors
from painminer.score.scoring import ScoreResult, score_card
from painminer.score.stoppers import Stopper, check_stoppers

__all__ = ["EvidenceCheck", "FactorScore", "ScoreResult", "Stopper", "check_stoppers", "compute_factors",
           "load_active_weights", "recalibrate", "score_card", "verify_evidence"]
