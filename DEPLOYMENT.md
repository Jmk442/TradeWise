# TradeWise external deployment

The website runs on Netlify, the Python service runs on Render, and records live in an independently owned MongoDB Atlas database. GitHub is the maintained source. The training changes are on `codex/written-ideas-training` in draft pull request #1.

## Website

Connect the Netlify project to this repository. Use `main` for approved releases and Deploy Previews for pull requests. The root `netlify.toml` builds `frontend` and supports direct visits to the app's pages.

Set `REACT_APP_BACKEND_URL` to the actual Render service URL, without `/api` at the end. This is a public website setting. Keep MongoDB and AI credentials on the backend. A missing backend URL stops the Netlify build.

The frontend uses npm with `package-lock.json` and `.npmrc`. The old Yarn lock is removed. The peer dependency setting accommodates the existing React and calendar dependencies. Emergent's editor-only packages are excluded from the independent build.

## Backend

Create the service from `render.yaml`. It selects one Starter instance at the approved US$7 monthly level. Automatic deployment is off while the draft branch is being checked. Run one worker so the monitoring tasks have one owner.

Provide these private environment settings in Render:

- `MONGO_URL`: the connection string for your own Atlas database user.
- `DB_NAME`: `tradewise_training`, or the exact database name chosen for the migration.
- `OPENAI_API_KEY`: your external AI account's key. The Emergent universal key is optional only in the original environment.
- `OPENAI_MODEL`: an available model supporting structured responses; the existing default is `gpt-5.5`.

`CORS_ORIGINS` names the website address. The supplied regex also allows this Netlify project's preview addresses. Update these settings if either project address changes.

`/health` checks database connectivity and reports the Render build commit plus whether an AI key is configured. The AI flag does not verify the key's validity or account allowance. Run one real assessment after configuration to check that separately.

Sources are checked every ten minutes while the service runs. Existing price alerts are checked every two minutes. The learning cards refresh delayed prices when opened and every two minutes while displayed. These checks require working source and market-data connections.

## Database migration

Create an Atlas free cluster in your own account. Use a database user limited to the intended database and allow the Render service's outbound addresses. Do not enable paid backup options without separate approval.

The Emergent **Production** database must be exported separately from Preview. Its managed production cluster blocks outside connections. Opening your own Atlas account does not automatically transfer its data.

1. Open the existing Trade Check Hub project, then Re-publish → Database → Go to database. Select Production.
2. Obtain a full production export through Emergent's supported export route or its support team. The viewer's Copy document control omits `_id`; manually copied documents alone do not preserve indexes or establish a complete backup.
3. Keep an unchanged local copy of the export. Record its checksum, collection names, counts and export time.
4. Restore into a separate empty Atlas database. Compare all collection counts and document IDs, inspect representative nested records, and check indexes and collection settings.
5. Test the external app against that restored database before changing the original deployment. Keep the original export until the new app and recovery procedure have been checked.

Emergent's live publish reference and a GitHub commit are different kinds of evidence. Match the exported source files before treating a newer Emergent publish as identical to GitHub's main branch.

See [Emergent's database migration guide](https://help.emergent.sh/database-mongodb) for the production connection restriction and export route, and [Netlify's Git workflow](https://docs.netlify.com/build/git-workflows/overview/) for previews and approved releases.

## Local checks

Install `backend/requirements-render.txt` and `backend/tests/requirements.txt`, plus pytest and pytest-xdist, in an isolated Python environment. Run:

```sh
python -m pytest backend/tests/test_learning.py backend/tests/test_ai_assess.py backend/tests/test_strategies.py
```

The tests use an isolated database and mock external HTTP calls. They do not write to Emergent or Atlas or incur AI usage.

From `frontend`, run `npm ci`, then build with `REACT_APP_BACKEND_URL` set. A local URL is suitable for a local build check; a deployed website requires its real backend address.

## Real data comparison preview

Analyse → Compare strategies runs two fixed long-only methods (20-session channel breakout and 20/50 simple moving average crossover), buy and hold, and cash over the same dates and starting money. Completed daily bars drive next-open entries. Costs, whole-share sizing, opening stop gaps and ambiguous same-bar exits are included. Full rules, source links, trade records and exclusions appear with the results. These are daily swing-trading examples; no intraday execution precision is implied.

Broker details are a separate, human-readable plan. Current limit price and quantity start blank; historical simulated entries are never converted into current orders. The learner can copy or download the plan for manual review at a broker. There is no broker login, funding, account linking or order-submission integration.

For a local preview without a database or AI key, build `frontend` with `REACT_APP_BACKEND_URL=''` and `REACT_APP_PREVIEW_READ_ONLY=true`. From the repository root run:

```sh
python -m uvicorn preview:app --app-dir backend --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787/`. This serves the built website and real-data comparison endpoint locally. Saved journals, database imports and AI assessments are unavailable in this mode. The regular Render deployment continues to run `server:app` with its configured database.
