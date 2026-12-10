# Certificates trusted for outbound HTTPS

Put the company proxy's root certificate here (Zscaler), as a `.pem`, `.crt` or `.cer` file (PEM or DER). It's a
public certificate, not a secret. At start-up the app adds every certificate in this folder to the standard public
ones and uses the result for outbound HTTPS (Azure Monitor, Log Analytics, the mail server); see `chargeback/tls.py`.

With no certificate here, nothing changes: Python's standard list is used.
