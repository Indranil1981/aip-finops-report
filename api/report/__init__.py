"""AI Platform FinOps report: builds the chargeback report for a period as a formatted Excel workbook.

Uses the chargeback engine (package `chargeback`, shared with the dashboard repository) for all calculations.
Scheduling, recipients and email are handled by the Logic App, not by this code.
"""
__version__ = "1.0.0"
