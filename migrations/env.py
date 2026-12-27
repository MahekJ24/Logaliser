from alembic import context

connection = context.config.attributes["connection"]
if connection is not None:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
