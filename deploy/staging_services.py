"""Stand-ins for the SMS provider and the mail server, for deploy/staging.sh only.

They listen on this computer and append what they receive to outbox.jsonl. A file named "sms-down" or "mail-down" in the
same folder makes that service fail, to test the error handling. "sms-slow" holds the seconds an SMS takes. Usage: staging_services.py FOLDER SMS_PORT MAIL_PORT
"""
import json
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

FOLDER = Path(sys.argv[1])
LOCK = threading.Lock()


def keep(**message):
    with LOCK, open(FOLDER / "outbox.jsonl", "a") as file:
        file.write(json.dumps(message) + "\n")


class SMS(BaseHTTPRequestHandler):
    def do_POST(self):
        data = {key: value[0] for key, value in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        if (FOLDER / "sms-down").exists():
            self.send_error(503)
            return
        if (FOLDER / "sms-slow").exists():
            time.sleep(float((FOLDER / "sms-slow").read_text()))
        keep(kind="sms", to=data["to"], text=data["message"], sender=data.get("from"), key_sent=bool(self.headers.get("apiKey")))
        body = json.dumps({"SMSMessageData": {"Recipients": [{"statusCode": 101, "number": data["to"], "status": "Success"}]}}).encode()
        self.send_response(201)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Mail(socketserver.StreamRequestHandler):
    def handle(self):
        if (FOLDER / "mail-down").exists():
            self.wfile.write(b"421 down\r\n")
            return
        self.wfile.write(b"220 staging\r\n")
        to = []
        while line := self.rfile.readline():
            word = line.strip().upper()
            if word.startswith(b"RCPT"):
                to.append(line.decode().strip()[8:].strip("<>: "))
            if word == b"DATA":
                self.wfile.write(b"354 go on\r\n")
                lines = []
                while (line := self.rfile.readline()).strip() != b".":
                    lines.append(line.decode())
                keep(kind="mail", to=to, text="".join(lines))
            self.wfile.write(b"221 bye\r\n" if word == b"QUIT" else b"250 ok\r\n")
            if word == b"QUIT":
                return


socketserver.ThreadingTCPServer.allow_reuse_address = True
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), SMS).serve_forever, daemon=True).start()
socketserver.ThreadingTCPServer(("127.0.0.1", int(sys.argv[3])), Mail).serve_forever()
