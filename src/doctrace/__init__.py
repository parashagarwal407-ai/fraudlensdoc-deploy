"""FraudLensDoc: forensics for PDF bank statements and payslips."""

import os

__version__ = "0.2.0"

# The OCR runtime (ONNX Runtime) reports usage to its maker over the internet unless this is set
# before it loads. The core pipeline must make no network calls.
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
