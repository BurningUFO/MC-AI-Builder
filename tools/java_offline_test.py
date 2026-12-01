"""Sub-5s offline Java unit test runner using cached JARs and JDK 17 (zero Minecraft boot)."""

from argparse import ArgumentParser
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache" / "m1"
GRADLE_CACHE = CACHE / "gradle"
MAIN_CLASSES = ROOT / "forge" / "build" / "classes" / "java" / "main"
FALLBACK_MAIN_CLASSES = CACHE / "offline-main-classes"
TEST_CLASSES = CACHE / "offline-test-classes"
TEST_SRC = ROOT / "forge" / "src" / "test" / "java"
MAIN_SRC = ROOT / "forge" / "src" / "main" / "java"


def find_java_home(explicit: Path | None = None) -> Path:
    appdata = Path(os.environ.get("APPDATA", ""))
    runtime = appdata / ".minecraft" / "runtime"
    candidates = [
        explicit,
        Path(os.environ["JAVA_HOME"]) if os.environ.get("JAVA_HOME") else None,
        runtime / "java-runtime-gamma-snapshot",
        runtime / "java-runtime-gamma",
        ROOT / "tools" / "java-17",
    ]
    for candidate in candidates:
        if candidate is None:
            continue
        javac = candidate / "bin" / ("javac.exe" if os.name == "nt" else "javac")
        if not javac.is_file():
            continue
        probe = subprocess.run([str(javac), "-version"], capture_output=True, text=True, check=False)
        output = f"{probe.stdout}\n{probe.stderr}"
        if "javac 17" in output:
            return candidate.resolve()
    raise RuntimeError("Java 17 JDK not found. Supply --java-home or set JAVA_HOME.")


def _find_cached_jar(root: Path, pattern: str) -> Path:
    matches = sorted(root.rglob(pattern))
    if not matches:
        raise FileNotFoundError(f"Offline cached JAR matching {pattern!r} not found under {root}")
    return matches[-1]


def offline_classpath_jars() -> list[Path]:
    wrapper_dists = GRADLE_CACHE / "wrapper" / "dists"
    junit_jar = _find_cached_jar(wrapper_dists, "junit-4.*.jar")
    hamcrest_jar = _find_cached_jar(wrapper_dists, "hamcrest-core-*.jar")
    gson_candidates = sorted((GRADLE_CACHE / "caches" / "modules-2" / "files-2.1").rglob("gson-2.10*.jar"))
    gson_jar = gson_candidates[-1] if gson_candidates else _find_cached_jar(wrapper_dists, "gson-*.jar")
    jars = [junit_jar, hamcrest_jar, gson_jar]
    mapped_mc = sorted((GRADLE_CACHE / "caches" / "forge_gradle").rglob("forge-1.20.1-*_mapped_official_1.20.1.jar"))
    if mapped_mc:
        jars.append(mapped_mc[-1])
    return jars


def offline_pure_sources() -> list[Path]:
    return [
        *sorted((MAIN_SRC / "dev" / "mcaibuilder" / "bridge" / "contracts").glob("*.java")),
        *sorted((MAIN_SRC / "dev" / "mcaibuilder" / "bridge" / "sim").glob("*.java")),
        MAIN_SRC / "dev" / "mcaibuilder" / "bridge" / "TerrainTraits.java",
    ]


def ensure_main_classes(javac: Path, jars: list[Path]) -> list[Path]:
    pure_sources = [src for src in offline_pure_sources() if src.is_file()]
    has_gradle_classes = MAIN_CLASSES.is_dir() and any(MAIN_CLASSES.rglob("*.class"))
    if has_gradle_classes:
        stale = False
        for src in pure_sources:
            rel_class = MAIN_CLASSES / src.relative_to(MAIN_SRC).with_suffix(".class")
            if not rel_class.is_file() or src.stat().st_mtime_ns > rel_class.stat().st_mtime_ns:
                stale = True
                break
        if not stale:
            return [MAIN_CLASSES]

    if FALLBACK_MAIN_CLASSES.exists():
        shutil.rmtree(FALLBACK_MAIN_CLASSES)
    FALLBACK_MAIN_CLASSES.mkdir(parents=True, exist_ok=True)
    cp_entries = [*( [str(MAIN_CLASSES)] if has_gradle_classes else [] ), *(str(j) for j in jars)]
    cp = os.pathsep.join(cp_entries)
    subprocess.run(
        [str(javac), "-encoding", "UTF-8", "--release", "17", "-cp", cp, "-d", str(FALLBACK_MAIN_CLASSES),
         *(str(src) for src in pure_sources)],
        cwd=ROOT,
        check=True,
    )
    return [FALLBACK_MAIN_CLASSES, MAIN_CLASSES] if has_gradle_classes else [FALLBACK_MAIN_CLASSES]


def run_offline_java_tests(java_home: Path | None = None) -> int:
    started = perf_counter()
    jdk = find_java_home(java_home)
    exe_suffix = ".exe" if os.name == "nt" else ""
    javac = jdk / "bin" / f"javac{exe_suffix}"
    java = jdk / "bin" / f"java{exe_suffix}"

    test_sources = sorted(TEST_SRC.rglob("*.java"))
    if not test_sources:
        raise RuntimeError(f"No Java test sources found in {TEST_SRC}")

    jars = offline_classpath_jars()
    main_dirs = ensure_main_classes(javac, jars)

    if TEST_CLASSES.exists():
        shutil.rmtree(TEST_CLASSES)
    TEST_CLASSES.mkdir(parents=True, exist_ok=True)

    compile_cp = os.pathsep.join([*(str(d) for d in main_dirs), *(str(j) for j in jars)])
    subprocess.run(
        [str(javac), "-encoding", "UTF-8", "--release", "17", "-cp", compile_cp, "-d", str(TEST_CLASSES),
         *(str(src) for src in test_sources)],
        cwd=ROOT,
        check=True,
    )

    test_class_names = []
    for src in test_sources:
        rel = src.relative_to(TEST_SRC).with_suffix("")
        if rel.name.endswith("Test") or rel.name.endswith("Tests"):
            test_class_names.append(".".join(rel.parts))

    if not test_class_names:
        raise RuntimeError(f"No *Test.java classes found under {TEST_SRC}")

    tmp_dir = CACHE / "tmp"
    home_dir = CACHE / "home"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)

    run_cp = os.pathsep.join([str(TEST_CLASSES), *(str(d) for d in main_dirs), *(str(j) for j in jars)])
    env = dict(os.environ)
    env.pop("JAVA_TOOL_OPTIONS", None)
    result = subprocess.run(
        [
            str(java),
            "-ea",
            f"-Duser.home={home_dir}",
            f"-Djava.io.tmpdir={tmp_dir}",
            "-cp",
            run_cp,
            "org.junit.runner.JUnitCore",
            *test_class_names,
        ],
        cwd=ROOT,
        env=env,
        check=False,
    )
    elapsed = perf_counter() - started
    print(f"Offline Java unit tests finished in {elapsed:.2f}s (exit={result.returncode}).", flush=True)
    return result.returncode


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--java-home", type=Path, default=None, help="Optional path to Java 17 JDK")
    args = parser.parse_args()
    return run_offline_java_tests(args.java_home)


if __name__ == "__main__":
    raise SystemExit(main())
