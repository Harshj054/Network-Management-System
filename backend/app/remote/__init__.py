"""Task 10.1: the remote / regional poller role (runs away from the central server).

Imports nothing that opens a database connection: a remote poller has no
database, only a local buffer and an HTTPS link upstream.
"""
