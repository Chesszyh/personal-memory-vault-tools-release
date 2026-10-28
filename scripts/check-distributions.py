"""Install wheel and sdist separately, checking CLI and bundled resources."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import venv


def main():
    root = Path(__file__).resolve().parents[1]
    package = root / "src/personal_vault"
    resources = ["schema.sql"] + sorted(
        str(path.relative_to(package))
        for directory in ("reader_static", "memory_review_static")
        for path in (package / directory).rglob("*") if path.is_file() and path.name != "README.md"
    )
    distribution_root = Path(sys.argv[1]).resolve()
    wheels = list(distribution_root.glob("*.whl"))
    sdists = list(distribution_root.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit("Expected exactly one wheel and one source distribution")
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    for artifact in wheels + sdists:
        with tempfile.TemporaryDirectory(prefix="pmv-package-") as temporary:
            work = Path(temporary)
            venv.create(work / "env", with_pip=True)
            binary = work / "env" / ("Scripts" if os.name == "nt" else "bin")
            python = binary / ("python.exe" if os.name == "nt" else "python")
            subprocess.run([str(python), "-m", "pip", "install", "--no-deps", str(artifact)],
                           cwd=work, env=environment, check=True)
            subprocess.run([str(binary / "personal-vault"), "--help"],
                           cwd=work, env=environment, check=True, stdout=subprocess.DEVNULL)
            subprocess.run([str(python), "-I", "-c", """
from contextlib import closing
import importlib.metadata
import importlib.resources
import json
import sqlite3
import sys
assert importlib.metadata.distribution('personal-memory-vault-tools').read_text('licenses/LICENSE')
package = importlib.resources.files('personal_vault')
for name in json.loads(sys.argv[1]):
    assert package.joinpath(name).read_bytes(), name
with closing(sqlite3.connect(':memory:')) as db:
    db.execute("CREATE VIRTUAL TABLE probe USING fts5(content, tokenize='trigram')")
    db.execute("INSERT INTO probe VALUES ('synthetic')")
    assert db.execute("SELECT count(*) FROM probe WHERE probe MATCH 'nth'").fetchone()[0] == 1
""", json.dumps(resources)], cwd=work, env=environment, check=True)
            print(f"Validated {artifact.name}: CLI, {len(resources)} resources, SQLite trigram", flush=True)


if __name__ == "__main__":
    main()
