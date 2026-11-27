# Database migrations

From the day you go live, every database change is a new numbered file here, for example
`0001_add_tax_columns.sql`. `migrate.py` applies each file once, in order, and records it.
Never edit `schema.sql` against a live database.
