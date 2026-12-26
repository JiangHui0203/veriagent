"""Post-training curation, 6-gate admission control, and declarative pipeline runner."""

from .admission import AdmissionReport, GateResult, admit_dataset
from .runner import AdmissionGateError, PostTrainingRunner, TrainingSpec

__all__ = [
    "AdmissionGateError",
    "AdmissionReport",
    "GateResult",
    "PostTrainingRunner",
    "TrainingSpec",
    "admit_dataset",
]
