"""
Sends one small review to a running Pulse, by hand: python test_review.py

It uses your AI key, so it must not run on its own: pytest also reads this
file when it is started without a folder.
"""

import json
import urllib.request

REVIEW = {
    "source": "cli",
    "diff": """diff --git a/app.js b/app.js
new file mode 100644
index 0000000..8b13789
--- /dev/null
+++ b/app.js
@@ -0,0 +1,2 @@
+const query = "SELECT * FROM users WHERE id = " + req.params.id;
+for(let i=0; i<1000000; i++) { doSomething(); }
""",
    "changed_files": ["app.js"],
}

if __name__ == "__main__":
    request = urllib.request.Request(
        "http://127.0.0.1:8000/api/review",
        data=json.dumps(REVIEW).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as answer:
        print(answer.status)
        print(json.dumps(json.load(answer), indent=2))
