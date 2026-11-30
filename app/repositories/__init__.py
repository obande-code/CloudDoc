"""Data-access functions.

Repositories own queries and persistence; services own rules. No HTTP concern and no commit
belongs in this package — the request-scoped session decides the transaction boundary.
"""
