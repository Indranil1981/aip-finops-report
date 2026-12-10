# Company certificates shipped with the code

Put the company proxy's root certificate here (Zscaler): `.pem`, `.crt`, `.cer` or `.der` (PEM or DER). It's a public
certificate, not a secret; never put a private key or `.pfx` here. Before each run, `chargeback/tls.py` builds the CA
bundle (as in the platform's DSP Function App) from the system's certificates, the certificates uploaded to the Function
App (`/var/ssl/certs`), and the ones in this folder. `/api/health` shows how many the code can see (`extraCertificates`).
