from pathlib import Path
import secrets

config = Path(__file__).resolve().parents[1] / 'integrations/searxng/config/settings.yml'
config.parent.mkdir(parents=True, exist_ok=True)
if not config.exists():
    config.write_text(f'''use_default_settings: true
server:
  secret_key: "{secrets.token_hex(32)}"
  limiter: false
  image_proxy: false
  base_url: http://127.0.0.1:8888/
search:
  formats: [html, json]
''')
    config.chmod(0o644)  # The container's unprivileged service user must read the file.
