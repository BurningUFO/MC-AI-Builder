"""Keep a closed copy of one disposable test save across a bridge rebuild."""

from ctypes import WinDLL, byref, wintypes
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import TEST_ROOT, legacy  # noqa: E402

from src.construction.client import BridgeClient
from src.core.building import write_json
from tests.companion_smoke import fixture
from tests.m1_smoke import require, wait_for
from tests.m5_a_smoke import PlayerChat


def main():
    pid_game, pid_monitor, folder = sys.argv[1:]
    game = Path(folder).resolve(strict=True)
    workspace = game.parent
    sandbox = TEST_ROOT.resolve()
    require(game.is_relative_to(sandbox) or game.is_relative_to(legacy(workspace.name).parent) and game.name.startswith("client-")
            and workspace.name == "medieval-house-full-bmc4-h62bp7sh"
            and (game / ".mcaibuilder-test").is_file(), "Expected the one active Medieval House test client")
    api = WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    api.OpenProcess.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.GetExitCodeProcess.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    nt = WinDLL("ntdll")
    nt.NtSuspendProcess.argtypes = (wintypes.HANDLE,)
    nt.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    client = api.OpenProcess(0x101000, False, int(pid_game))
    monitor = api.OpenProcess(0x0800, False, int(pid_monitor))
    require(bool(client) and bool(monitor), "Could not open the verified test processes")

    class TestClient:
        def poll(self):
            if api.WaitForSingleObject(client, 0) != 0:
                return None
            code = wintypes.DWORD()
            require(api.GetExitCodeProcess(client, byref(code)), "Read isolated client exit code")
            return code.value

    child = TestClient()
    bridge = BridgeClient(game / "config" / "mcaibuilder.json")
    status = bridge.status()
    require(status["job"]["state"] == "running" and status["job"]["source_project"] == "medieval_house",
            "This is the live Medieval House job")
    require(nt.NtSuspendProcess(monitor) == 0, "Hold the test harness's temporary directory during normal game shutdown")
    try:
        proof_file = workspace / "test-access-platform.json"
        proof = json.loads(proof_file.read_text(encoding="utf-8"))
        corners = ("20 -60 28 20 -60 29", "21 -59 28 21 -59 29",
                   "22 -58 28 22 -58 29", "23 -57 28 35 -57 29")
        chat = PlayerChat(game)
        for region in corners:
            chat.submit(child, f"/fill {region} minecraft:air replace minecraft:cobblestone")
        for pos in proof["cells"]:
            require(fixture(child, game, "read", pos)["block"]["id"] == "minecraft:air",
                    f"Removed the test support at {pos}")
        proof["removed_before_checkpoint"] = True
        write_json(proof_file, proof)

        def quiet():
            state = bridge.status()
            npc = state["npc"]
            return state if state["job"]["temporary_blocks"] == 0 and npc["doors_opened"] == npc["doors_restored"] else None

        quiet_frame = wait_for(child, quiet, "doors clear and no active scaffold during the checkpoint", seconds=55)
        (game / ".mcaibuilder-stop").touch()
        print("External test supports removed. Saving and closing the live client normally.", flush=True)
        for _ in range(18):
            if api.WaitForSingleObject(client, 10000) == 0:
                break
        require(child.poll() == 0, "The isolated client must save and exit cleanly")
        source = game / "saves" / "m1-construction"
        require((source / "level.dat").is_file() and any((source / "region").glob("*.mca")), "The saved world is present")
        recovery = workspace / "checkpoint"
        recovery.mkdir()
        shutil.copytree(source, recovery / source.name, ignore=shutil.ignore_patterns("session.lock"))
        write_json(recovery / "checkpoint.json",
                   {"job_id": quiet_frame["job"]["job_id"], "processed": quiet_frame["job"]["processed"],
                    "verified_clean_exit": True, "observer_mode": "spectator", "resume_source": str(workspace)})
        print(f"Saved checkpoint after {quiet_frame['job']['processed']} steps at {recovery}", flush=True)
    finally:
        nt.NtResumeProcess(monitor)
        api.CloseHandle(monitor)
        api.CloseHandle(client)


if __name__ == "__main__":
    main()
