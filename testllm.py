
import requests
import time
import os
currenttime = time.time()
# API_KEY = os.environ.get("GEMINI_API_KEY")
API_KEY="AQ.Ab8RN6JI5z2AQK7VFPlcV6NFSD2jXSsOZ3Wj8yM3qODE9kFqIQ"

MODEL ="gemini-2.5-flash"

if not API_KEY:
    raise SystemExit("Set GEMINI_API_KEY in the environment before running this script.")

url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"

headers = {
    "Content-Type": "application/json",
    "X-goog-api-key": API_KEY
}

payload = {
    "contents": [
        {
            "parts": [
                {"text": "output only in json format. what should i click to install codeblocks, availabe options next, cancel, back"},
            ]
        }
    ]
}

try:
    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=30
    )

    response.raise_for_status()

    data = response.json()
    answer = data["candidates"][0]["content"]["parts"][0]["text"]

    print("Gemini response:")
    print(answer)

except requests.exceptions.RequestException as e:
    print("API request failed:", e)

except (KeyError, IndexError):
    print("Unexpected API response:")
    print(response.text)
currenttime = time.time() - currenttime
print(f"Time taken: {currenttime:.2f} seconds")
