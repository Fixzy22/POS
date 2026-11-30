# YOKy Enterprise — Online POS System

A web-based POS application for **YOKy Enterprise**, a food spices retailer. Track inventory in singles, boxes, and rows; record sales; and print customer receipts.

## Features

- **Admin authentication** — Secure login with role-based access
- **Dashboard** — Overview of spices, low-stock alerts, and recent sales
- **Inventory management** (admin) — Add spices with single/box/row pricing and stock entry
- **Point of Sale** — Sell by single unit, box, or row with automatic stock deduction
- **Customer Receipts** — Create receipts with customer name and print instantly
- **Sales history** — Full transaction records with print option
- **Inventory logs** (admin) — Audit trail of all stock changes

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Point the app at Neon

Copy `.env.example` to `.env` and set `DATABASE_URL` and `SECRET_KEY`.

### 3. Run the server

```bash
python app.py
```

### 4. Open in browser

Go to [http://localhost:5000](http://localhost:5000)

### Default login

| Field    | Value     |
|----------|-----------|
| Username | `YOKy`          |
| Password | `559900ok`      |

## Unit Types

| Unit   | Description                                      |
|--------|--------------------------------------------------|
| Single | Individual spice packet/sachet                   |
| Box    | Carton of singles (default: 12 per box)          |
| Row    | Bulk pack / shelf row (default: 72 singles)      |

Stock is tracked internally in **single units**. Enter inventory using any combination of singles, boxes, and rows.

## Printing Receipts

1. **Point of Sale** — Complete sale → receipt opens and prints automatically
2. **Receipts** — Build a cart, enter customer name, click **Create & Print Receipt**
3. **Sales / Sale Detail** — Click **Print** on any past transaction

## Usage

1. **Login** as `YOKy`
2. **Inventory** — Add spices with prices per single, box, and row
3. **Point of Sale** or **Receipts** — Select products, choose unit type, checkout
4. **Sales** — View history and reprint receipts
5. **Stock Logs** — Monitor inventory changes

## Project Structure

```
POS/
├── app.py              # Main Flask application & routes
├── config.py           # YOKy Enterprise branding settings
├── db.py               # Database setup & migrations
├── units.py            # Single/box/row conversion helpers
├── requirements.txt    # Python dependencies
├── .env                # DATABASE_URL and SECRET_KEY (not committed)
├── templates/          # HTML templates
└── static/             # CSS & JavaScript
```

## Database

The app uses Neon Postgres. Copy `.env.example` to `.env` and set `DATABASE_URL` to the Neon pooled connection string (`sslmode=require`). Tables are created on first launch.

To copy the live SQLite file off Render (`/var/data/pos.db`) into Neon, save it as `pos.db` and run:

```bash
python migrate_to_neon.py
```

## Deploying on Vercel

1. Import this folder as a Vercel project (Flask is detected from `app.py`).
2. Set environment variables:
   - `DATABASE_URL` — Neon pooled connection string
   - `SECRET_KEY` — a long random string (sessions break on every cold start without it)
3. Deploy. Python 3.12 is set in `.python-version`.

Vercel has no persistent disk. All inventory, users, and sales live in Neon.

## Security Notes

- Change the default admin password immediately
- Set `SECRET_KEY` in the Vercel project environment
- The Neon connection string stays in `.env` / Vercel env vars, never in source
- Rotate the Neon password if it was ever pasted into a script or chat
