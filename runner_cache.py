"""Per-candidate evidence for local rebuilds. Publication always reruns every test."""
import hashlib
import json
import os
import plistlib
import shutil
import tempfile
from pathlib import Path

import pipeline as p

# This manifest builds the standalone runner from Tests and NotchUsageCore only.
# A different manifest (plugins, generated sources, resources, etc.) needs a fresh build.
MANIFEST = "dc4873b584abfd96a851bfa34cd5504ab63f680eb5e9785418bcf78afa0513c9"
MAX_SIZE = 64 * 2**20
CLI_SCRIPT = "cd2470dd8049bdde5d52a12b8e954be28868d7d9c3b4ea8abb2a94bdfb7d421c"


def fingerprint(root, sha):
    return evidence(root, sha).get("key", "")


def evidence(root, sha):
    """Hash the clean export before executing anything from it."""
    try:
        if (not sha or not (root / "Package.swift").is_file()
                or p.digest(root / "Package.swift") != MANIFEST
                or any(root.glob("Package@*.swift"))
                or any((root / name).exists() for name in (".build", ".swiftpm", "build-home"))):
            return {}
        info = plistlib.loads((root / p.PLIST).read_bytes())
        for key in ("CFBundleShortVersionString", "CFBundleVersion"):
            del info[key]
        inputs, files = [], []
        for file in sorted(root.rglob("*")):
            if file.is_symlink():
                return {}
            if file.is_file():
                name = str(file.relative_to(root))
                digest = p.digest(file)
                files.append((name, digest, file.stat().st_mode & 0o777))
                if name != p.PLIST:
                    inputs.append((name, digest))
        toolchain = [p.run(args, root, timeout=10) for args in (
            ["/usr/bin/swift", "--version"], ["/usr/bin/xcrun", "--show-sdk-path"],
            ["/usr/bin/xcrun", "--show-sdk-build-version"])]
        # Preserve the existing SHA-bound release key, including old installations.
        data = json.dumps([sha, inputs, toolchain, os.uname().release]).encode()
        normalized = plistlib.dumps(info)
        def key(purpose, entries):
            payload = [purpose, entries, toolchain, os.uname().release, os.uname().machine]
            return hashlib.sha256(json.dumps(payload).encode() + normalized).hexdigest()
        # Tests read README and Info.plist at runtime. They can share a compiled
        # runner across such changes, never a pass count.
        code = [row for row in files if row[0] not in (p.PLIST, "README.md")
                and not (row[0].startswith("docs/") and row[0].endswith(".md"))]
        result = dict(key=hashlib.sha256(data + normalized).hexdigest(),
                      exact=key("tests-v1", files),
                      runner=key("runner-v1", [r for r in code if not r[0].startswith("Sources/NotchUsage/")]))
        scripts = dict(inputs)
        if (scripts.get("Scripts/build-app.sh") == p.LOCAL_BUILD_SCRIPT
                and scripts.get("Scripts/bundle-wecom-cli.sh") == CLI_SCRIPT):
            result.update(binary=key("local-binary-v1", code),
                          bundle=key("local-bundle-v1", code + [r for r in files if r[0] == p.PLIST]))
        return result
    except (OSError, ValueError, KeyError, TypeError, p.Invalid, plistlib.InvalidFileException):
        return {}


def prior_app(home, job, keys, kind):
    """Only a signed local candidate from the same job and matching inputs."""
    prior = job.get("priorBuild") or {}
    stamp = prior.get("packageStamp") or {}
    if (not keys.get(kind) or stamp.get(kind) != keys[kind] or not prior.get("artifact")
            or not prior.get("checksum") or stamp.get("sha") != prior.get("sha")):
        return None
    try:
        app = Path(prior["artifact"])
        root = home.resolve() / "releases" / job["id"]
        if (app.name == "Nexus.app" and app.resolve() == app and app.parent.parent == root
                and p.verify(app) == prior["checksum"]):
            return app
    except (OSError, ValueError, KeyError, p.Invalid, plistlib.InvalidFileException):
        pass
    return None


class RunnerCache:
    def __init__(self, home, job_id):
        self.path = home / "tasks" / job_id / "test-runner"
        self.home = home

    def safe(self):
        return self.path.parent.resolve() == self.home.resolve() / "tasks" / self.path.parent.name

    def capture(self, binary, key):
        # Copy outside the writable sandbox before any test can modify the product.
        try:
            if not key or not self.safe() or not 0 < binary.stat().st_size <= MAX_SIZE:
                return None
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(dir=self.path.parent) as td:
                temp = Path(td) / "runner"
                shutil.copyfile(binary, temp)
                temp.chmod(0o600)
                checksum = p.digest(temp)
                temp.replace(self.path)
            return dict(key=key, checksum=checksum)
        except OSError:
            return None

    def restore(self, root, sha, stamp):
        if not stamp or not stamp.get("key") or fingerprint(root, sha) != stamp["key"]:
            return None
        return self.copy_verified(root, stamp)

    def restore_migration(self, root, keys, prior):
        stamp = prior.get("runnerStamp") or {}
        if (not keys.get("runner") or stamp.get("runner") != keys["runner"]
                or not prior.get("sha") or prior["sha"] != stamp.get("sha")):
            return None
        return self.copy_verified(root, stamp)

    def copy_verified(self, root, stamp):
        try:
            if (not self.safe() or self.path.is_symlink() or not self.path.is_file()
                    or self.path.stat().st_size > MAX_SIZE or not stamp.get("checksum")):
                return None
            # Always execute a private copy in the new release export.
            binary = root / ".build" / "debug" / p.RUNNER
            binary.parent.mkdir(parents=True)
            shutil.copyfile(self.path, binary)
            if p.digest(binary) != stamp.get("checksum"):
                binary.unlink()
                return None
            binary.chmod(0o700)
            return binary
        except OSError:
            return None

    def discard(self):
        try:
            if self.safe():
                self.path.unlink(missing_ok=True)
        except OSError:
            pass
