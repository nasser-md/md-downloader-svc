# md-downloader-svc

Self-hosted yt-dlp service for the MD app.

- `POST /resolve` {url} -> formats
- `GET /stream?url=&fid=&name=` -> file (Range supported)
- `GET /health`

Docker: `docker build -t md-svc . && docker run -p 7860:7860 md-svc`
