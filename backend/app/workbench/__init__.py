"""The workbench: colleagues' accounts, their sessions, and the conversations given to them.

`auth` is DESIGN_WORKBENCH.md sections 4.1 and 4.2 as functions that touch no
database (CHAT-TASK-040): usernames, passwords, their digests and the session
tokens. The account and session services that read and write the tables are
built on it later (W-02).
"""
