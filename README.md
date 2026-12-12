# DukanOS | Smart Retail Management

DukanOS is a Flask-based retail operations prototype for local shops and kirana stores. It brings everyday store workflows into one dashboard.

## Features

- **Overview dashboard:** product count, daily and monthly sales, inventory value, weekly sales chart, low-stock watch, expiry watch and recent invoices.
- **Inventory:** add, edit, delete, search and filter products; track unit, selling price, quantity, low-stock threshold and optional expiry date.
- **Billing / POS:** create multi-item bills, calculate discounts, select payment method, validate available stock and automatically record stock reductions.
- **Invoices:** view and print customer invoices.
- **Sales register:** search transactions, filter by payment method and date range, and export sales as CSV.
- **Stock history:** review stock movements created by opening stock, manual stock adjustments and completed sales.
- **Supplier directory:** create, edit and delete supplier contacts.
- **Smart insights:** rule-based restock suggestions and expiry monitoring. These are transparent business rules, not output from a trained AI model.
- **Reports:** current-month and all-time revenue, six-month revenue chart and top-selling products.

## Tech stack

- Python 3
- Flask
- Flask-SQLAlchemy / SQLAlchemy
- SQLite by default
- Chart.js for browser charts
- HTML and CSS

## Run locally on Windows

Open PowerShell in the project folder:

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:5000` in your browser.

The application creates the SQLite database in `instance/dukanos.db` on first run. If an older DukanOS database is present, the startup migration adds the newer product and stock-history columns without dropping existing inventory.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Set a long, random secret for production deployments. |
| `DATABASE_URL` | Optional SQLAlchemy database URL. If omitted, local SQLite is used. |
| `FLASK_DEBUG` | Set to `1` only for local development. |

A PostgreSQL URL can be supplied through `DATABASE_URL`. The application normalizes legacy `postgres://` URLs.

## Deploying

Use a Python web service with:

**Build command**
```bash
pip install -r requirements.txt
```

**Start command**
```bash
gunicorn app:app
```

Set `SECRET_KEY` in the hosting provider's environment settings. For hosted use, configure a persistent database (recommended: PostgreSQL) or persistent storage for SQLite. A container's local filesystem may be temporary, so a default SQLite database can be lost when the service is redeployed or restarted.

## Important project scope

- Smart Insights are rule-based stock and expiry recommendations. The project does not call a trained AI model or external AI API.
- This is currently a single-store prototype and does not include user accounts, roles or multi-store access control.
- Supplier records are maintained in the app, but supplier purchase orders and payment reconciliation are not implemented.
- Sales CSV export currently exports the full transaction register.

## Submission checklist

1. Run the app locally and test adding a product.
2. Create a test bill and verify that stock decreases.
3. Open the invoice and test browser printing.
4. Test sales filters and CSV export.
5. Add, edit and delete a supplier.
6. Check Smart Insights and Reports after recording sample sales.
7. Push source code to a public GitHub repository. Do not commit `.env`, `venv/`, or the local SQLite database.
8. Deploy with a persistent database and add the live URL to the hackathon submission.
9. Record a short demo showing the complete shop workflow.

## Data and privacy

The included `instance/dukanos.db` is the database from the uploaded working project, retained for local continuity. It is excluded from Git by `.gitignore`. Review and clear any test customer or supplier information before sharing screenshots or a public demo.


## OpenAI-powered Store Assistant

DukanOS includes an optional AI Assistant that answers store questions using a compact snapshot of inventory, sales totals, low-stock products, expiry alerts, and top-selling products. It uses the OpenAI Responses API. It does not edit store records or place orders.

### Local setup

1. Copy `.env.example` to `.env`.
2. Add your OpenAI API key to `OPENAI_API_KEY` in `.env`.
3. Keep `.env` private. Never commit it, paste the key into chat, or expose it in browser JavaScript.
4. Install updated dependencies with `python -m pip install -r requirements.txt`.
5. Restart the Flask app and open **AI Assistant** from the sidebar.

Optional: set `OPENAI_MODEL` in `.env` to a model available to your API project. The default is `gpt-6.2-sol`.

API usage may incur separate charges and is subject to your account's limits. For a student, have a parent or guardian review and manage any API account, billing, and payment method. The feature remains optional; the rest of DukanOS works without an API key.

For hosted deployment, add `OPENAI_API_KEY` and `OPENAI_MODEL` as private environment variables in the hosting provider. Never add the key to GitHub or a public file.
