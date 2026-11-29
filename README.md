# Formats · Editorial Workflow Automation

Formats turns a news item into six Russian-language deliverables: an email, Telegram and Instagram posts, a push notification, a banner, and a press release. It can assemble the accepted copy into one private Google document. An editor can also hand off an approved news story as the first section of the document.

## How it works

1. **Submit.** FastAPI and Jinja2 provide the editorial workspace. An authenticated editor submits a story. SQLite stores the source text and job state.
2. **Generate and validate.** A background worker creates an editorial brief through the OpenAI Responses API. A writing pass returns structured copy. Python measures format limits and checks required lines before saving the accepted text and its formatting metadata.
3. **Deliver.** A separate worker creates or reuses a Google document, applies headings and text styles, and verifies the delivered result. If delivery is retried, it uses the saved copy and reuses the document associated with the job.

The queue supports lease renewal and recovery after interruption. The Google integration uses OAuth with PKCE and limited `drive.file` access. The newsroom handoff uses a separate server-to-server credential and deduplicates requests by source job ID.

## Try the local demo

Use Python 3.13 and a virtual environment. Install the pinned dependencies and start the demo:

```sh
python -m pip install -r requirements.txt
python scripts/run_demo.py
```

Choose a passphrase, then sign in as `demo` at <http://127.0.0.1:18080/formats/login>. Paste [the sample story](examples/news.txt), submit it, and follow the job from the queue to the demo result in History. The demo uses a simulated result and temporary storage. It makes no external API calls and removes its temporary database when it exits. Stop with Ctrl+C. If the port is in use, run `python scripts/run_demo.py --port 18082`.

The runtime includes the optional OpenAI and Google integrations. The demo runs entirely on the local machine. A separate HTTPS instance can configure its own `FORMATS_ORIGIN`, register `/formats/oauth/google/callback` under that origin, and supply its own credentials through the file-based settings in [config.py](formats/config.py) and the worker modules.

## Run the tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The tests use temporary databases and simulated provider boundaries. They cover login and session handling, claim recovery, format validation, styled Google Docs export, the newsroom handoff, and delivery retries.

```sh
docker build --target test -t formats-portfolio:test .
docker run --rm --network none formats-portfolio:test
```
