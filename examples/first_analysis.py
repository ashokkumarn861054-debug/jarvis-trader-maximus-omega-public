"""Ask the running application about one instrument and preview a paper order for it.

Start the server, then in another terminal:

    python examples/first_analysis.py --email you@example.com --instrument RELIANCE.NS

The password is asked for. The account is created if it does not exist and the server allows registration. Indian
shares need JARVIS_UPSTOX_PRIVATE_USE_ACK=true on the server, or your own imported price file. To try the screens with
made-up prices, start the server with JARVIS_SIMULATION_ENABLED=true and add --simulated; everything is then labelled.
Nothing is traded: the last step only asks the risk rules what they would say.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from typing import Any

import httpx


def call(client: httpx.Client, method: str, path: str, **options: Any) -> Any:
    answer = client.request(method, f"/api/v1{path}", **options)
    if answer.status_code != 200:
        raise SystemExit(f"{method} {path} answered {answer.status_code}: {answer.json().get('detail', answer.text)}")
    return answer.json()


def sign_in(client: httpx.Client, email: str, password: str) -> str:
    credentials = {"email": email, "password": password, "cookie": False}
    answer = client.post("/api/v1/auth/login", json=credentials)
    if answer.status_code != 200:
        answer = client.post("/api/v1/auth/register", json=credentials)
    if answer.status_code != 200:
        raise SystemExit(f"Could not sign in: {answer.json().get('detail', answer.text)}")
    return str(answer.json()["access_token"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--email", required=True)
    parser.add_argument("--instrument", default="RELIANCE.NS")
    parser.add_argument("--simulated", action="store_true", help="use made-up prices (development only)")
    args = parser.parse_args(argv)
    password = os.environ.get("JARVIS_NEW_PASSWORD") or getpass.getpass("Password (12 characters or more): ")
    with httpx.Client(base_url=args.url, timeout=120.0) as client:
        health = call(client, "GET", "/health")
        print(f"{health['app']} {health['version']}: {health['status']}")
        client.headers["Authorization"] = f"Bearer {sign_in(client, args.email, password)}"

        question = {"question": f"How does {args.instrument} look?", "instrument": args.instrument}
        answer = call(client, "POST", "/assistant/ask", json={**question, "simulated": args.simulated})
        print(f"\nAgents run: {len(answer['agents'])}")
        print(answer["answer"])

        quote = call(client, "GET", f"/markets/quote/{args.instrument}")
        price = quote.get("last") or quote["ask"]
        kind = quote["data_class"].replace("_", " ")
        print(f"\nPrice {price} ({kind}, from {quote['provider']}, {quote['timestamp']})")
        order = {
            "instrument": args.instrument,
            "side": "BUY",
            "order_type": "MARKET",
            "quantity_lots": 1,
            "stop_loss": round(price * 0.98, 2),
            "idempotency_key": "example-preview-000001",
        }
        preview = call(client, "POST", "/demo/orders/preview", json=order)
        decision = preview["decision"]
        print(f"\nA paper buy of 1 with a stop 2% below would be {'allowed' if decision['approved'] else 'refused'}.")
        for check in decision["checks"]:
            if not check["passed"]:
                print(f"  - {check['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
