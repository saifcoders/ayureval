# AyurEval Frontend (COGNEXA)

React + Vite + Tailwind CSS frontend for the AyurEval Ayurvedic Knowledge & Evidence Verification backend.

## Available Scripts

- `npm run dev` — Start the Vite dev server (port 5173)
- `npm run build` — Production build to `dist/`
- `npm run preview` — Preview the production build locally

## Configuration

Configure the backend API URL via environment variable:

| Variable | Default | Description |
|----------|---------|-------------|
| `VITE_API_BASE_URL` | `http://localhost:8000/api/v1` | Backend FastAPI base URL (set to `https://ayureval.onrender.com/api/v1` in production) |
| `VITE_APP_TITLE` | `AyurEval | AI-Powered Ayurveda Verification` | Browser tab title |

Copy `frontend/.env.example` to `frontend/.env` and fill in values before running locally.

## Deployment (Vercel)

Connect this repository to Vercel and set:

- Build command: `npm run build`
- Output directory: `dist`
- Environment variable `VITE_API_BASE_URL` → `https://ayureval.onrender.com/api/v1`
