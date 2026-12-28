# Demo media

These scripts record a real basecrate session, run against the sample API in `examples/fake_api.py`, and build the demo
video, GIF and social card from it.

Requirements: Node 20 or later, `ffmpeg` and `ffprobe` on PATH, and basecrate installed in `.venv` (`pip install -e .`).
To use another interpreter, set `PYTHON` to its full path. Port 19040 must be free.

Set up once, from this folder:

```sh
npm install
npx playwright install chromium
```

To reuse an existing Playwright install, set `PLAYWRIGHT_DIR` to the folder that contains its `node_modules`.

## Regenerate

From this folder:

| Command | Writes |
| --- | --- |
| `npm run capture` | `website/demo-data.json` |
| `npm run record` | `assets/demo.mp4`, `assets/demo.gif` |
| `npm run og` | `assets/og-preview.png` |
| `npm run page` | `assets/page.png`, a screenshot of the browsable page |

Then copy the video, the card and the screenshot to `website/` and take the poster from the video:

```sh
cp ../../assets/demo.mp4 ../../assets/og-preview.png ../../assets/page.png ../../website/
ffmpeg -y -ss 12 -i ../../website/demo.mp4 -frames:v 1 -vf scale=1280:-1 -q:v 5 -update 1 ../../website/poster.jpg
```

The output is saved as printed, except that Windows path separators are shown as `/`. Captions and timings are in
`capture.mjs`. `terminal-player.js` and `terminal-player.css` are also in `website/`. Keep the copies identical.
