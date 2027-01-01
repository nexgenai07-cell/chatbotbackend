from django.db import DatabaseError, connection, migrations, transaction

# apps/ai/authz.py SCOPES (written out here because a migration must not change when the code does)
SCOPES = ("catalog", "orders", "customers", "reports", "payments", "store", "disclosure")


def forwards(apps, schema_editor):
    group = apps.get_model("auth", "Group")
    for scope in SCOPES:
        group.objects.get_or_create(name=f"ai_{scope}")
    if connection.vendor != "postgresql":
        return
    from apps.ai.pgvector_setup import create_column
    try:
        with transaction.atomic():      # a savepoint: a server without pgvector must not stop the deploy
            create_column()
    except DatabaseError:
        print("\n  pgvector is not installed: the document search compares vectors in Python instead."
              "\n  Later: install it and run  python manage.py enable_pgvector")


def backwards(apps, schema_editor):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE knowledge_chunks DROP COLUMN IF EXISTS embedding_vec")


class Migration(migrations.Migration):
    dependencies = [("ai", "0008_assistant_layers"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(forwards, backwards)]
