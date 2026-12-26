# Patch the staged copy of play.py

The Sprite service declares port 8080. Fly requires the app to listen on
`0.0.0.0` on the declared port. The binding change adds an explicit
`--host` while preserving the loopback default for local runs.
[Fly.io service registration](https://docs.fly.io/sprites/concepts/services#register-the-services)

The measurement hook reports the presence of a fixed set of candidate
client-address HTTP header names as seen by the app. The response contains
no header values or socket peer address. It cannot show whether a value
was supplied by a client or written by a proxy. Public runs suppress the
standard request access log. The runbook applies the patch to the archive
staging directory.

```diff
--- a/play.py
+++ b/play.py
@@ -20,6 +20,8 @@
 ROOT = Path(__file__).resolve().parent
 STATIC = ROOT / "static"
 BODY_LIMIT = 4096
+PEER_HEADERS = ("CF-Connecting-IP", "Client-IP", "Fly-Client-IP", "Forwarded",
+                "True-Client-IP", "X-Client-IP", "X-Forwarded-For", "X-Real-IP")
 VISIT_ROUTE = re.compile(r"/api/visits/([^/]+)(?:/(answer|let-in|hint))?")
 BLOCKED = frozenset({"asshole", "bitch", "cunt", "dick", "fuck", "fucking", "shit"})
 
@@ -196,12 +198,17 @@
 
 
 class PlayServer(ThreadingHTTPServer):
-    def __init__(self, port, database):
+    def __init__(self, port, database, host="127.0.0.1"):
         self.store = VisitStore(database)
-        super().__init__(("127.0.0.1", port), PlayHandler)
+        super().__init__((host, port), PlayHandler)
 
 
 class PlayHandler(BaseHTTPRequestHandler):
+    def log_message(self, format, *args):
+        # Public runs omit request paths and peer addresses from access logs.
+        if self.server.server_address[0] == "127.0.0.1":
+            super().log_message(format, *args)
+
     def setup(self):
         self.request.settimeout(10)
         super().setup()
@@ -262,6 +269,8 @@
         if path == "/api/visits" and method == "POST":
             json_body(self.read_body(), set(), allow_empty=True)
             return 201, store.create()
+        if path == "/api/peer-headers" and method == "GET":
+            return 200, {"names": [name for name in PEER_HEADERS if name in self.headers]}
         if path == "/api/horse" and method == "GET":
             return 200, store.read_horse()
         if route:
@@ -304,11 +313,12 @@
 
 def main():
     parser = argparse.ArgumentParser(description=__doc__)
+    parser.add_argument("--host", default="127.0.0.1")
     parser.add_argument("--port", type=int, default=8790)
     parser.add_argument("--db", type=Path, default=ROOT / "visits.sqlite3")
     args = parser.parse_args()
-    with PlayServer(args.port, args.db) as server:
-        print(f"Rhyme or Let Me In: http://127.0.0.1:{server.server_port}", flush=True)
+    with PlayServer(args.port, args.db, args.host) as server:
+        print(f"Rhyme or Let Me In: http://{args.host}:{server.server_port}", flush=True)
         try:
             server.serve_forever()
         except KeyboardInterrupt:
```
