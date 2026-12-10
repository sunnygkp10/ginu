import os

__version__ = "0.4.0"

# ONNX Runtime starts Microsoft's telemetry uploader as it is imported, and
# that thread can abort the process on its way out. The variable has to be
# set before the first import by anyone, third-party packages included;
# `disable_telemetry_events()` (inference/backends/_ort.py) comes too late.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is open source under the Apache License "
    "2.0 (Apache-2.0; see LICENSE and NOTICE). The licence gives no right to "
    "the Ginu name or logo. To work on Ginu, use a source checkout, not the "
    "installed app."
)
