"""ASTRA web trading robot. Start it with:  python app.py

  python app.py            connect to MetaTrader 5
  python app.py --paper    practice account on real recorded MT5 prices
  python app.py --offline  practice account on made-up prices, without MetaTrader 5
  python app.py --port N   use another port (default: PORT in .env, or 5000)
"""
from __future__ import annotations

import argparse
import socket
import sys
import webbrowser
from threading import Timer

from config import check_env_or_exit, env_first, load_env_file


def free_port(start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise SystemExit("No free port found")


def main() -> None:
    load_env_file()
    check_env_or_exit()
    parser = argparse.ArgumentParser(description="ASTRA web trading robot")
    parser.add_argument("--paper", action="store_true", default=env_first("BROKER_MODE").lower() == "paper", help="practice account on real recorded prices, no real orders")
    parser.add_argument("--offline", action="store_true", help="made-up prices, works without MetaTrader 5")
    parser.add_argument("--balance", type=float, default=float(env_first("PAPER_BALANCE") or 10000), help="practice starting balance")
    parser.add_argument("--port", type=int, default=int(env_first("PORT") or 5000))
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args()

    try:
        import uvicorn
        from ui_main import create_app
    except ModuleNotFoundError as exc:
        raise SystemExit(f"\n  Missing package '{exc.name}'. Install everything with:\n  python -m pip install -r requirements.txt\n")

    port = free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  ASTRA is running at  {url}\n  Press Ctrl+C to stop\n", flush=True)
    if not args.no_browser:
        Timer(1.5, webbrowser.open, [url]).start()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # headlines can hold characters that this terminal cannot show
    app = create_app(paper=args.paper or args.offline, balance=args.balance, offline=args.offline)
    app.state.desk.echo = True
    uvicorn.run(app, host="127.0.0.1", port=port,
                log_level="warning", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
