from __future__ import annotations

import os
import tempfile
from pathlib import Path


TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="iot-sentinel-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TEST_DATA_DIR / 'test.db').as_posix()}"
os.environ["CHECKPOINT_DB_PATH"] = str(TEST_DATA_DIR / "checkpoints.db")
os.environ["LLM_PROVIDER"] = "openai"
os.environ["OPENAI_API_KEY"] = ""
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["RAG_PROVIDER"] = "lexical"
os.environ["MONITORING_ENABLED"] = "false"
os.environ["MONITORING_USE_LLM"] = "false"
