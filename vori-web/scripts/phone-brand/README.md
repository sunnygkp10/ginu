Phone app brand art (iOS + Android). Icon = face mark alone (public/icon-source/mark-master.png on #050505).
Lockup = that face + the drawn Wordmark.tsx SVG, rendered by headless Chrome from lockup.html (replace REPO)
to /tmp/phonelogo/lockup_raw.png, then `uv run --with pillow python build.py` writes the iOS and Android assets.
