"""pytest 引导：在导入 app 之前把工作流数据库指到临时文件，保证场景隔离。"""
import os
import pathlib
import tempfile

_TMP_DIR = pathlib.Path(tempfile.mkdtemp(prefix="geotech-wf-pytest-"))
os.environ.setdefault("WORKBENCH_DB", str(_TMP_DIR / "workbench.sqlite3"))
