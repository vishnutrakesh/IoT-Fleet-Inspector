"""Start the API and Streamlit together, stopping both if either exits."""
import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler,build_opener

from dotenv import load_dotenv
from backend.config import ROOT,local_token


def main():
    os.chdir(ROOT)
    load_dotenv(ROOT/".env")
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--api-only",action="store_true")
    args=p.parse_args()
    token=local_token()
    api_port=int(os.getenv("FLEET_API_PORT","8000"))
    ui_port=int(os.getenv("FLEET_UI_PORT","8501"))
    env=dict(os.environ,FLEET_API_TOKEN=token,FLEET_API_URL=f"http://127.0.0.1:{api_port}",
             PYTHONPATH=os.pathsep.join([str(ROOT),os.environ.get("PYTHONPATH","")]))
    children=[]
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    try:
        api=[sys.executable,"-m","uvicorn","backend.api:create_app","--factory","--host","127.0.0.1","--port",str(api_port)]
        children.append(subprocess.Popen(api,env=env))
        opener=build_opener(ProxyHandler({}))
        for _ in range(100):
            if children[0].poll() is not None:
                raise SystemExit("Backend exited. Check the terminal and port settings.")
            try:
                with opener.open(env["FLEET_API_URL"]+"/api/health",timeout=0.5) as r:
                    if r.status==200:
                        break
            except OSError:
                time.sleep(0.1)
        else:
            raise SystemExit("Backend startup timed out")
        if not args.api_only:
            children.append(subprocess.Popen([sys.executable,"-m","streamlit","run","dashboard/app.py",
                "--server.port",str(ui_port),"--server.address","127.0.0.1","--server.headless","true"],env=env))
            print(f"Fleet dashboard: http://127.0.0.1:{ui_port}",flush=True)
        while all(c.poll() is None for c in children):
            time.sleep(0.4)
        if any(c.poll() not in (None,0) for c in children):
            raise SystemExit(1)
    except KeyboardInterrupt:
        pass
    finally:
        for c in reversed(children):
            if c.poll() is None:
                c.terminate()
        for c in children:
            try:
                c.wait(timeout=8)
            except subprocess.TimeoutExpired:
                c.kill()
                c.wait()


if __name__=="__main__":
    main()
