"""AI Platform FinOps report: builds the chargeback report for a period as a formatted Excel workbook.

Uses the chargeback engine (package `chargeback`, shared with the dashboard repository) for all calculations.
The Function App also schedules the report and emails it through SMTP (endpoints.py, mailer.py).
"""

__version__ = "1.1.0"
