# AgriConnect v3

AgriConnect is a Flask marketplace prototype for direct farmer-to-buyer crop sales. It separates verified market observations from synthetic examples, treats forecasts as estimates, and never adds an automatic platform commission. Farmers control asking prices; exceptional prices can be submitted for moderation.

## Run on Windows / VS Code

1. Open this folder in VS Code and create a virtual environment in the project: `py -m venv .venv`.
2. Activate it in PowerShell: `.\.venv\Scripts\Activate.ps1`.
3. Install dependencies: `python -m pip install -r requirements.txt`.
4. Copy `.env.example` to `.env`, set a unique `SECRET_KEY`, and choose an administrator password with at least eight characters (letters and digits). `.env` is local and ignored by Git.
5. Initialize and run: `flask --app app run`. The app creates its SQLite schema idempotently at `database\agriconnect.db`, regardless of current directory.
6. Visit `http://127.0.0.1:5000`. Default local admin credentials are `admin@agriconnect.local` / `Admin12345`; change them in `.env` before exposing the app. A farmer must be approved by an admin before listing.

Use `flask --app app backup-db` for an explicit SQLite backup. `flask --app app reset-db --yes` is destructive, makes a backup first, then recreates schema/master records. Ordinary startup and seeding never drop user data. Optional synthetic forecast-only rows can be added with `flask --app app seed-demo`; they are `is_verified=False`, source `SAMPLE-DEMO`, and never enter fair-price calculations.

## Uploaded crop images on Render

Crop image files are stored separately from the database. Render's service filesystem is ephemeral, so configure a persistent disk for the web service (for example, mount it at `/var/data`) and set `CROP_UPLOAD_DIR=/var/data/crop-images` in the service environment. New uploads will then survive deploys and restarts. The app serves uploads from this configured directory; on local development it defaults to `static/images`. Images already lost from an ephemeral filesystem cannot be restored from the database and must be uploaded again.

Curated uploaded photos can also be shipped with the app as `static/images/upload_*.svg` companions. When present, these SVGs embed and display the photo instead of its corresponding JPG/WebP file; they are not vector tracings. Runtime uploads still require persistent storage.

## Pricing and forecasts

Market prices are not fabricated or hardcoded. The default crop catalogue includes common grains, pulses, vegetables, fruits, spices and cash crops, and startup adds missing defaults without resetting existing data. Legacy Maize, Okra and Ladies Finger records are consolidated under Corn and Ladyfinger while preserving their references; unused Banana records are removed. Administrators can add more crops and enter or import verified observations with state, district and market. Forecast requests use verified prices for the selected crop and location; synthetic `SAMPLE-DEMO` rows are used only when there are no verified rows for that scope and the result is explicitly labelled as demo data. Forecasts require at least 30 distinct price dates.

The forecasting pipeline builds time-aware lag and rolling-window features, evaluates a random-forest regressor on a chronological one-step holdout, and reports MAE/RMSE alongside a naïve last-price MAE baseline and the holdout sample count. The displayed uncertainty range is an indicative horizon-scaled range from holdout residuals, not a statistically calibrated interval or a guarantee of horizon-specific accuracy. Models are cached by crop/location and refreshed when the input history changes. Run `flask --app app train-price-models` to train and save models for eligible verified crop/location histories. Model artifacts (`*.joblib`) and aggregate `metrics.json` are stored in `ml_models/`; histories without adequate data are reported as skipped.

## Razorpay test configuration

The app only confirms online payments after signature verification and a server-side provider fetch validates the order ID, amount and captured state. Set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` and a webhook secret in `.env` using credentials from your Razorpay **Test Mode** dashboard. Never put the secret in the browser or commit credentials. Without keys, online checkout displays “Payment gateway not configured”; COD remains available.

Razorpay's published test values (confirm the current values in the official Razorpay testing documentation before use):

- Test card: `4111 1111 1111 1111` (future expiry, any CVV; test mode only).
- UPI successful simulation: `success@razorpay`.
- UPI failed simulation: `failure@razorpay`.

Configure the webhook URL as `https://<your-host>/webhook/razorpay`, select payment captured/failed, order paid and refund processed events, and enter the matching `RAZORPAY_WEBHOOK_SECRET`. For local testing, expose the local port with a trusted HTTPS tunnel (for example, `ngrok http 5000`) and use the tunnel HTTPS URL in the Razorpay dashboard. Do not share production secrets. This code does not establish a Razorpay Route marketplace settlement arrangement: online proceeds are not claimed as paid out to a farmer. Payout records require an admin-entered settlement reference.

The self-test uses an isolated SQLite database and a narrowly scoped mock gateway adapter for local payment lifecycle checks. It does not claim that a real payment was transferred. Live test payments, network webhook delivery, bank settlement, government DBT and optional external integrations require credentials and configuration outside this project.

## Image credits

Crop images are original compact SVG fallback illustrations generated for this project: `crop_tomato.svg`, `crop_onion.svg`, `crop_paddy.svg`, `crop_groundnut.svg`, `crop_chilli.svg`, `crop_potato.svg`, `crop_default.svg`, and `hero.svg`. No external photographs or third-party image assets are bundled.

## Data and privacy

The project stores only the last four digits entered in the ID field; never submit a full Aadhaar number. Do not upload sensitive identity documents to the public static image directory. Phone visibility defaults off. Messages and listings are public only where the corresponding UI makes them visible; never place bank details or secrets in messages.

## Development commands

- `flask --app app selftest` — local integration self-test.
- `flask --app app seed-demo` — optional synthetic forecasting sample.
- `flask --app app train-price-models` — train and save models from verified market-price histories.
- `flask --app app run-subscriptions` — generate due order requests; it does not charge a payment mandate.
- `flask --app app backup-db` — copy SQLite database to timestamped backup.
- `flask --app app reset-db --yes` — explicit destructive reset after backup.
