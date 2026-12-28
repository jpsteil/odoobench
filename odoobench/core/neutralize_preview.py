"""Lists what neutralizing a database would change, without changing anything.

This must cover the same records as OdooBench.neutralize_database().
"""

from dataclasses import dataclass
from typing import Any, Dict, List

from ..docker.neutralize_sql import KEY_COLUMNS_SQL, KEY_FILES_SQL, KEY_PARAMETERS_SQL
from .backup_restore import OdooBench
from .server_status import database_ssh, describe_email, read_columns, run_queries

ITEM_LIMIT = 500  # Names of each kind

_TABLES = (
    'delivery_carrier', 'fetchmail_server', 'ir_act_server', 'ir_attachment', 'ir_config_parameter', 'ir_cron',
    'ir_mail_server', 'ir_model_data', 'mail_mail', 'mail_mail_res_partner_rel', 'mail_message', 'payment_acquirer',
    'payment_provider', 'queue_job', 'res_company', 'res_partner', 'res_users', 'res_users_apikeys', 'website',
)


@dataclass
class Change:
    """Records of one kind that would change."""
    title: str
    effect: str
    count: int
    items: List[str]  # Names, at most ITEM_LIMIT


def get_neutralize_preview(tool: OdooBench, config: Dict[str, Any]) -> List[Change]:
    """Get everything that neutralizing would change. The count is 0 for kinds without changes.

    Raises an exception if a part cannot be read, because the list would not be complete.
    """
    with database_ssh(tool, config) as ssh:
        columns = read_columns(tool, config, ssh, _TABLES)
        if 'ir_mail_server.active' not in columns or 'ir_cron.active' not in columns:
            raise Exception("This is not an Odoo database.")
        rows, error = run_queries(tool, config, ssh, {
            'columns': "SELECT coalesce(jsonb_agg(jsonb_build_array(table_name, column_name,"
                       " quote_ident(table_name), quote_ident(column_name)) ORDER BY table_name, column_name), '[]')"
                       f" AS found FROM ({KEY_COLUMNS_SQL}) AS key_columns",
        })
        if not rows:
            raise Exception(error.strip() or "The database did not answer in time.")

        kinds = _get_kinds(columns, rows['columns']['found'])
        queries = {
            str(index): f"""
                SELECT count(*) AS count, coalesce((array_agg(label ORDER BY label))[1:{ITEM_LIMIT}], '{{}}') AS items
                FROM (SELECT left(coalesce(label, '(no name)'), 300) AS label FROM ({source}) AS labels) AS named
            """
            for index, (_, _, source) in enumerate(kinds)
        }
        rows, error = run_queries(tool, config, ssh, queries)
    if len(rows) < len(queries):
        raise Exception(error.strip() or "The database did not answer in time.")
    return [
        Change(title, effect, rows[str(index)]['count'], rows[str(index)]['items'])
        for index, (title, effect, _) in enumerate(kinds)
    ]


def _get_kinds(columns: set, key_columns: List[list]) -> List[tuple]:
    """Get (title, effect, query) of each kind of change. The queries return the names as label."""
    def has(*names):
        return all(name in columns for name in names)

    def name_of(table, column='name'):
        if not has(f'{table}.{column}'):
            return f"'number ' || {table}.id"
        # Translated names are JSON, with one name per language
        value = f"to_jsonb({table}.{column})"
        return f"coalesce({value} ->> 'en_US', {value} #>> '{{}}')"

    kinds = [(
        "Outgoing mail servers", "Switched off, and their address and login removed",
        f"""
            SELECT {name_of('ir_mail_server')} || ' (' || coalesce(smtp_host, 'no host') || ')'
                   || CASE WHEN active THEN '' ELSE ', already off' END AS label
            FROM ir_mail_server WHERE active OR smtp_host IS DISTINCT FROM 'disabled.example.com'
        """,
    )]

    cron_name = name_of('ir_cron', 'cron_name')
    if has('ir_model_data.module', 'ir_model_data.name', 'ir_model_data.res_id'):
        cron_name += (
            " || CASE WHEN id IN (SELECT res_id FROM ir_model_data WHERE module = 'base'"
            " AND name = 'autovacuum_job') THEN ' (cleanup of Odoo itself)' ELSE '' END"
        )
    kinds.append((
        "Scheduled actions", "Switched off", f"SELECT {cron_name} AS label FROM ir_cron WHERE active",
    ))

    if has('mail_mail.state'):
        subject, recipients, join = describe_email(columns)
        kinds.append((
            "Emails", "Deleted (waiting, failed and cancelled ones)",
            f"""
                SELECT coalesce({subject}, '(no subject)') || coalesce(', to ' || nullif({recipients}, ''), '')
                       || CASE mail_mail.state WHEN 'outgoing' THEN ' (waiting)' WHEN 'exception' THEN ' (failed)'
                          ELSE ' (cancelled)' END AS label
                FROM mail_mail {join} WHERE mail_mail.state IN ('outgoing', 'exception', 'cancel')
            """,
        ))
    if has('queue_job.state'):
        states = "'pending', 'enqueued', 'started'"
        effect = "Marked as failed"
        if has('queue_job.date_cancelled'):
            states += ", 'wait_dependencies'"
            effect = "Cancelled"
        kinds.append((
            "Unfinished queue jobs", effect,
            f"""
                SELECT {name_of('queue_job')} || ' (' || replace(state, '_', ' ') || ')' AS label
                FROM queue_job WHERE state IN ({states})
            """,
        ))
    if has('fetchmail_server.active'):
        kinds.append((
            "Incoming mail servers", "Switched off, and their address and login removed",
            f"""
                SELECT {name_of('fetchmail_server')} || CASE WHEN active THEN '' ELSE ' (already off)' END AS label
                FROM fetchmail_server
                {"WHERE active OR server IS DISTINCT FROM 'disabled.example.com'" if has('fetchmail_server.server')
                 else ""}
            """,
        ))

    for table in ('payment_provider', 'payment_acquirer'):
        if has(f'{table}.state'):
            kinds.append((
                "Payment providers", "Disabled",
                f"SELECT {name_of(table)} || ' (' || state || ')' AS label FROM {table} WHERE state != 'disabled'",
            ))
        if has(f'{table}.is_live'):
            kinds.append((
                "Live payment providers", "Switched to test mode",
                f"SELECT {name_of(table)} AS label FROM {table} WHERE is_live",
            ))
    if has('delivery_carrier.active', 'delivery_carrier.prod_environment', 'delivery_carrier.delivery_type'):
        outside = "delivery_type NOT IN ('fixed', 'base_on_rule')"
        kinds.append((
            "Shipping carriers", "Switched to test mode, and switched off if they connect to a shipping company",
            f"""
                SELECT {name_of('delivery_carrier')} || ' (' || delivery_type || ')' AS label
                FROM delivery_carrier WHERE prod_environment OR (active AND {outside})
            """,
        ))
    if has('ir_act_server.webhook_url', 'ir_act_server.state'):
        kinds.append((
            "Webhooks", "Their address is removed",
            f"""
                SELECT {name_of('ir_act_server')} AS label FROM ir_act_server
                WHERE state = 'webhook' AND webhook_url IS DISTINCT FROM 'neutralization - disable webhook'
            """,
        ))

    if has('res_users_apikeys.user_id'):
        kinds.append((
            "API keys of users", "Deleted, so programs that use them cannot sign in to this copy",
            f"""
                SELECT {name_of('res_users_apikeys')} || coalesce(', of ' || u.login, '') AS label
                FROM res_users_apikeys LEFT JOIN res_users u ON u.id = res_users_apikeys.user_id
            """,
        ))
    # Only where they are stored. The keys themselves are never read.
    sources = [
        f"SELECT {_quote(_describe_column(table, column))} || ' (' || count(*) || ')' AS label"
        f" FROM {quoted_table} WHERE length({quoted_column}) > 0 HAVING count(*) > 0"
        for table, column, quoted_table, quoted_column in key_columns
    ]
    if has('ir_attachment.res_model', 'ir_attachment.res_field'):
        sources.append(
            "SELECT 'File: ' || res_model || ' ' || res_field || ' (' || count(*) || ')' AS label"
            f" FROM ir_attachment {KEY_FILES_SQL} GROUP BY res_model, res_field"
        )
    sources.append(f"SELECT 'System parameter: ' || key AS label FROM ir_config_parameter {KEY_PARAMETERS_SQL}")
    kinds.append((
        "Keys and passwords for outside services", "Removed", " UNION ALL ".join(sources),
    ))

    kinds.append((
        "Company names", "Get [TEST] in front",
        "SELECT name AS label FROM res_company WHERE name NOT LIKE '[TEST]%'",
    ))
    settings = [
        "SELECT 'Enterprise license code: made invalid' AS label FROM ir_config_parameter"
        " WHERE key = 'database.enterprise_code' AND value NOT LIKE 'NEUTRALIZED-%'",
        "SELECT 'Enterprise license details: removed (' || key || ')' AS label FROM ir_config_parameter"
        " WHERE key IN ('database.expiration_date', 'database.expiration_reason')",
        "SELECT 'Custom email servers: switched off' AS label FROM ir_config_parameter"
        " WHERE key = 'mail.use_email_servers' AND value != 'False'",
    ]
    if has('website.robots_txt'):
        settings.append(
            f"SELECT 'Hidden from search engines: ' || {name_of('website')} AS label FROM website"
            " WHERE robots_txt IS NULL OR robots_txt != E'User-agent: *\\nDisallow: /'"
        )
    kinds.append(("Settings", "Changed", " UNION ALL ".join(settings)))
    return kinds


def _describe_column(table: str, column: str) -> str:
    """Get a readable name of a column, like "delivery carrier: ups access key"."""
    return f"{table.replace('_', ' ')}: {column.replace('_', ' ')}"


def _quote(text: str) -> str:
    """Quote a text for SQL."""
    return "'" + text.replace("'", "''") + "'"
