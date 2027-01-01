"""Self-service content: what a supervisor gives the AI about their business.

`document` is DESIGN_SELF_SERVICE_CONTENT.md sections 15.2 and 15.3 as functions
that touch no database (CHAT-TASK-223): the document's shape, checking one whole
section, item ids and sources, the size counted as the AI is given it, the
difference between two documents, and the names that look restricted. The
building of a `BotConfig` (CHAT-TASK-224), the tables and the services come later.
"""
