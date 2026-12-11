"""Run the native GameOps services against an already provisioned local PostgreSQL."""

import argparse
from contextlib import closing, contextmanager
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic, sleep
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
FRONTEND = PROJECT / "frontend"
STATE = PROJECT / ".gameops-local"
MODEL = "gemma4:e4b"
MODEL_DIGEST = "eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b"
RAG_MODELS = ("BAAI/bge-m3", "Qwen/Qwen3-Reranker-0.6B")


class LocalError(Exception):
    """A diagnostic that is safe to print without connection details."""


def command_version(command):
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise LocalError(f"{command[0]} 검사 실패. 설치 또는 서비스 상태를 확인하세요.") from None
    return result.stdout.strip()


def json_at(url):
    address = urlsplit(url)
    with closing(HTTPConnection(address.hostname, address.port, timeout=2)) as connection:
        connection.request("GET", address.path)
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise ValueError("JSON object expected")
    return payload


def port_is_free(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def verify_ollama(origin):
    from src.agent.context_budget import SUPPORTED_OLLAMA_VERSIONS

    try:
        version = json_at(origin + "/api/version")["version"]
        tags = json_at(origin + "/api/tags")["models"]
        installed = any(row.get("name") == MODEL for row in tags)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
        raise LocalError("Ollama /api/version 또는 /api/tags 검사 실패.") from None
    if version not in SUPPORTED_OLLAMA_VERSIONS or not installed:
        raise LocalError(f"Ollama 지원 버전과 {MODEL} 설치 상태를 확인하세요.")


def verify_requirements(args):
    if (sys.version_info[:2] != (3, 12) or platform.system() != "Darwin"
            or platform.machine() != "arm64"):
        raise LocalError("Apple Silicon macOS와 Python 3.12 arm64 가상환경이 필요합니다.")
    if sys.prefix == sys.base_prefix:
        raise LocalError("Python 가상환경의 인터프리터로 실행하세요.")
    if args.api_port == args.frontend_port:
        raise LocalError("API와 Frontend에 서로 다른 포트를 지정하세요.")
    for name, port in (("API", args.api_port), ("Frontend", args.frontend_port)):
        if not port_is_free(port):
            raise LocalError(f"{name} 포트 {port} 사용 중. 기존 서비스 상태를 확인하거나 다른 포트를 지정하세요.")

    node = command_version(["node", "--version"])
    numbers = re.fullmatch(r"v(\d+)\.(\d+)\.\d+", node)
    if not numbers:
        raise LocalError("Node.js 버전을 확인할 수 없습니다.")
    major, minor = map(int, numbers.groups())
    if not ((major == 22 and minor >= 13) or major >= 24):
        raise LocalError("Node.js ^22.13.0 또는 >=24.0.0이 필요합니다.")
    npm = command_version(["npm", "--version"])
    docker = command_version(["docker", "info", "--format", "{{.ServerVersion}}"])
    if not (FRONTEND / "node_modules/vite/bin/vite.js").is_file():
        raise LocalError("frontend 디렉터리에서 npm ci를 실행하세요.")
    if args.frontend == "preview" and not (FRONTEND / "dist/index.html").is_file():
        raise LocalError("Preview 실행 전 frontend 디렉터리에서 npm run build를 실행하세요.")
    print(f"Python {platform.python_version()} · Node {node} · npm {npm} · Docker {docker}", flush=True)


def verify_environment(args):
    from huggingface_hub import snapshot_download
    from torch.backends import mps

    from src.agent.context_budget import load_answer_tokenizer
    from src.api.config import load_api_settings
    from src.api.lifespan import verify_reader_connection
    from src.rag.reader_engine import create_rag_reader_engine
    from src.sql_tool.reader_engine import create_sql_reader_engine

    try:
        origin = load_api_settings().ollama_base_url.rstrip("/")
        address = urlsplit(origin)
        port = address.port or 80
    except ValueError:
        raise LocalError("GAMEOPS_OLLAMA_SERVER_URL 또는 API 환경변수 값을 확인하세요.") from None
    if address.scheme != "http" or address.hostname != "127.0.0.1" or address.port is None:
        raise LocalError("로컬 실행에는 http://127.0.0.1:<port> Ollama 주소를 지정하세요.")
    if port in (args.api_port, args.frontend_port):
        raise LocalError("Ollama에 API와 Frontend가 사용하지 않는 포트를 지정하세요.")

    os.environ.setdefault("PGCONNECT_TIMEOUT", "5")
    for role, make_engine in (("sql", create_sql_reader_engine), ("rag", create_rag_reader_engine)):
        try:
            engine = make_engine()
            try:
                verify_reader_connection(engine, f"gameops_{role}_reader")
            finally:
                engine.dispose()
        except Exception as error:
            raise LocalError(
                f"{role.upper()} Reader 연결/세션 검사 실패 ({type(error).__name__}). "
                f"DB 초기화와 {role.upper()}_READER_* 설정을 확인하세요."
            ) from None

    if not mps.is_available():
        raise LocalError("PyTorch MPS를 사용할 수 없습니다.")
    for model in RAG_MODELS:
        try:
            cache = Path(snapshot_download(model, local_files_only=True))
            weights = (*cache.glob("*.safetensors"), *cache.glob("pytorch_model*.bin"))
            if not (cache / "config.json").is_file() or not any(path.is_file() for path in weights):
                raise ValueError("missing cache files")
        except (OSError, ValueError):
            raise LocalError(f"{model} 로컬 가중치 캐시를 확인하세요.") from None
    try:
        tokenizer = load_answer_tokenizer()
    except Exception as error:
        raise LocalError(f"Gemma Tokenizer 검사 실패 ({type(error).__name__}). OLLAMA_MODELS를 확인하세요.") from None
    if tokenizer.model_digest != MODEL_DIGEST:
        raise LocalError("로컬 Gemma 설치 digest가 Phase 8C의 검증값과 다릅니다.")

    can_start_ollama = port_is_free(port)
    if can_start_ollama:
        # With no server this CLI prints a connection warning and reports the client version.
        from src.agent.context_budget import SUPPORTED_OLLAMA_VERSIONS

        version = command_version(["ollama", "--version"]).split()
        if not version or version[-1] not in SUPPORTED_OLLAMA_VERSIONS:
            raise LocalError("지원하는 네이티브 Ollama 버전을 설치하세요.")
    else:
        verify_ollama(origin)
    print("SQL·RAG Reader, MPS, 로컬 모델 캐시, Ollama 설정 확인 완료.", flush=True)
    return origin, port, can_start_ollama


@contextmanager
def service_lock():
    STATE.mkdir(mode=0o700, exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def current_run():
    try:
        path = STATE / (STATE / "current").read_text().strip()
        return path, (path / "status").read_text().strip()
    except FileNotFoundError:
        return None, "대기"


def wait_for(condition, check_children, description, seconds):
    deadline = monotonic() + seconds
    while True:
        check_children()
        try:
            if condition():
                return
        except (OSError, HTTPException, ValueError):
            pass
        if monotonic() >= deadline:
            raise LocalError(f"{description} 대기 시간 초과 ({seconds}초).")
        sleep(0.25)


def run_services(args):
    with service_lock() as acquired:
        if not acquired:
            raise LocalError("로컬 실행기가 이미 동작 중입니다. status 또는 stop을 사용하세요.")

        run = Path(mkdtemp(prefix="run-", dir=STATE))
        current = STATE / "current.tmp"
        current.write_text(run.name + "\n")
        current.replace(STATE / "current")
        children = {}
        interrupted = False

        def interrupt(*_):
            nonlocal interrupted
            interrupted = True

        def check_children():
            if interrupted or (run / "stop").exists():
                raise InterruptedError
            for name, process in children.items():
                if (code := process.poll()) is not None:
                    raise LocalError(f"{name} 종료 코드 {code}. {run / (name + '.log')}을 확인하세요.")

        def stage(message):
            status = run / "status.tmp"
            status.write_text(message + "\n")
            status.replace(run / "status")
            print(message, flush=True)

        def start(name, command, cwd, env):
            check_children()
            with (run / f"{name}.log").open("xb") as log:
                children[name] = subprocess.Popen(command, cwd=cwd, env=env, stdout=log,
                                                  stderr=subprocess.STDOUT, start_new_session=True)

        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, interrupt)
        status = "종료됨"
        try:
            stage(f"Preflight · 로그 {run}")
            native_env = dict(os.environ, HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
            verify_requirements(args)
            origin, port, can_start = verify_environment(args)

            if can_start:
                stage("Ollama 시작 중")
                ollama_env = dict(native_env, OLLAMA_HOST=f"127.0.0.1:{port}",
                                  OLLAMA_CONTEXT_LENGTH="8192", OLLAMA_NO_CLOUD="1")
                start("ollama", ["ollama", "serve"], PROJECT, ollama_env)
                wait_for(lambda: json_at(origin + "/api/version").get("version"),
                         check_children, "Ollama HTTP", 30)
                verify_ollama(origin)
            else:
                print("기존 Ollama 사용 중", flush=True)

            api = f"http://127.0.0.1:{args.api_port}"
            stage("FastAPI Startup · 모델 로딩 및 Reader 검사")
            api_env = dict(native_env, PGCONNECT_TIMEOUT=os.environ["PGCONNECT_TIMEOUT"])
            start("api", [sys.executable, "-m", "uvicorn", "src.api.main:app",
                          "--host", "127.0.0.1", "--port", str(args.api_port),
                          "--workers", "1", "--http", "h11"], PROJECT, api_env)
            wait_for(lambda: json_at(api + "/health").get("status") == "ok",
                     check_children, "FastAPI Startup /health", 240)
            stage("FastAPI Startup 완료 · /ready 확인 중")
            wait_for(lambda: json_at(api + "/ready").get("status") == "ready",
                     check_children, "FastAPI Readiness", 15)

            frontend = f"http://127.0.0.1:{args.frontend_port}"
            stage(f"Vite {args.frontend} 시작 중")
            vite = ["node", "node_modules/vite/bin/vite.js"]
            if args.frontend == "preview":
                vite.append("preview")
            vite.extend(["--host", "127.0.0.1", "--port", str(args.frontend_port), "--strictPort"])
            start("frontend", vite, FRONTEND, dict(native_env, GAMEOPS_API_TARGET=api))
            wait_for(lambda: json_at(frontend + "/ready").get("status") == "ready",
                     check_children, "Vite /ready 프록시", 30)
            stage(f"Ready · Frontend {frontend} · FastAPI {api}")
            while True:
                check_children()
                sleep(0.25)
        except InterruptedError:
            pass
        except (LocalError, ImportError, OSError):
            status = "실패"
            raise
        finally:
            stage("종료 중")
            for name, process in reversed(tuple(children.items())):
                # The Popen object owns this unreaped child. No PID from disk is signalled.
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        status = "종료 미완료"
                        print(f"{name} PID {process.pid}의 정상 종료를 확인하지 못했습니다.", file=sys.stderr)
            stage(status)


def port_arg(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("포트는 1~65535 범위여야 합니다.")
    return port


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "start"):
        command = commands.add_parser(name)
        command.add_argument("--api-port", type=port_arg, default=8000)
        command.add_argument("--frontend-port", type=port_arg, default=4173)
        command.add_argument("--frontend", choices=("dev", "preview"), default="dev")
    commands.add_parser("status")
    commands.add_parser("stop")
    args = parser.parse_args()
    try:
        if args.command == "start":
            run_services(args)
        elif args.command == "preflight":
            verify_requirements(args)
            verify_environment(args)
        else:
            with service_lock() as idle:
                run, state = current_run()
                if args.command == "status":
                    print(f"{'동작 중' if not idle else '실행 중인 실행기 없음'} · {state}")
                elif idle or run is None:
                    print("종료를 요청할 실행기가 없습니다.")
                else:
                    (run / "stop").touch()
                    print("종료를 요청했습니다. status에서 완료 상태를 확인할 수 있습니다.")
    except (LocalError, ImportError, OSError) as error:
        detail = str(error) if isinstance(error, LocalError) else type(error).__name__
        print(f"로컬 실행 오류 · {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
