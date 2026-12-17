"""Internal CLI used by update_modules.sh; all state is written by the orchestrator."""
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
  token = os.getenv("ORCHESTRATOR_TOKEN", "")
  if not token:
    print("ORCHESTRATOR_TOKEN is not configured", file=sys.stderr)
    return 1
  request = urllib.request.Request(
    "http://127.0.0.1:8090/modules/notify",
    data=json.dumps({"modules": sys.argv[1:] or None}).encode(),
    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    method="POST",
  )
  try:
    with urllib.request.urlopen(request, timeout=600) as response:
      result = json.load(response)
  except (urllib.error.URLError, TimeoutError) as exc:
    print(f"Module notification request failed: {type(exc).__name__}", file=sys.stderr)
    return 1
  print(json.dumps(result, ensure_ascii=False))
  return 1 if result.get("failed") or result.get("source_errors") else 0


if __name__ == "__main__":
  sys.exit(main())
