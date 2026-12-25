"""Receive the webhooks of the app: python receive_webhooks.py 8080

Set NX_WEBHOOK_KEY to the signing key. Put this behind the web server that has your certificate, so
that the app sends over HTTPS.
"""

import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from nx_finetuning import webhooks

LARGEST = 1_000_000


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > LARGEST:
            return self.answer(413)
        try:
            message = webhooks.check(
                self.rfile.read(size), dict(self.headers), os.environ["NX_WEBHOOK_KEY"]
            )
        except webhooks.WebhookRefused as error:
            print("Refused:", error, flush=True)
            return self.answer(400)
        # The app sends a message again when it did not hear your answer. The ID is then the same.
        with sqlite3.connect("webhooks.db") as seen:
            seen.execute("CREATE TABLE IF NOT EXISTS message (id TEXT PRIMARY KEY)")
            if seen.execute("INSERT OR IGNORE INTO message VALUES (?)", [message.id]).rowcount:
                print(message.data["summary"], flush=True)
                for item in message.data["items"]:
                    print(f"  {item['place']}: {item['title']}. {item['reason']}", flush=True)
        return self.answer(204)

    def answer(self, status):
        self.send_response(status)
        self.end_headers()


server = HTTPServer(("127.0.0.1", int(sys.argv[1])), Receiver)
print("Waiting for messages at", server.server_address, flush=True)
server.serve_forever()
