"""OT edge collector for one-way transfer through a data diode (Task 10.2).

Runs inside the OT network, polls OT devices with the same K2 collectors the
central poller uses, and pushes results across a unidirectional gateway --
as UDP datagrams or as files for diodes that replicate files. Nothing here
ever waits for, or reads, a reply: on a real diode there is none.

The package must import without a database or the central settings, so
frame/bundle/sender are pure and `collector` loads the scheduler lazily.
"""
