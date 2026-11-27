
import time
import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

start_time = time.time()

MODEL = "qwen3.5:0.8b"
URL = "http://localhost:11434/api/chat"

payload = {
    "model": MODEL,
    "messages": [
        {
            "role": "user",
            "content": (
                "how to be a doctor"
            )
        }
    ],
    "stream": False,
    "think": False,
    "format": "json",
    "options": {"temperature": 0, "num_predict": 4000},
}

try:
    request = Request(
        URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=120) as response:
        data = json.loads(response.read())
    answer = data["message"]["content"]

    print("Ollama response:")
    print(answer)

    print("Model:", data.get("model"))
except HTTPError as e:
    print(f"API request failed: HTTP {e.code}")

except (URLError, TimeoutError, OSError) as e:
    print("API request failed:", e)

except (KeyError, ValueError):
    print("Unexpected API response:")
    print(response.text)

print(f"Time taken: {time.time() - start_time:.2f} seconds")
