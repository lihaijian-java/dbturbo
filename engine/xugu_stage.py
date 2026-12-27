"""Load a new Xugu table across bounded transactions, then publish it by rename."""
from contextlib import closing
from dataclasses import replace
from itertools import islice
import re
import secrets

from connections import Totals
from dump import require


# The trial server rejects transactions exceeding 10,000 changes (E14024).
# Leave headroom. Never adjust the global limit or commit into a user's table.
LIMIT = 8000


def stage_of(t, state):
    name = state.get("stage")
    require(isinstance(name, str) and re.fullmatch(r"DBT_[A-F0-9]{24}", name),
            "Invalid staging table in checkpoint")
    return replace(t, name=name)


def identity(db, stage):
    # The name is locally generated, validated above and never taken from SQL.
    require(re.fullmatch(r"DBT_[A-F0-9]{24}", stage.name), "Invalid staging name")
    info = db.query_rows("SELECT SCHEMA_ID,TABLE_ID FROM USER_TABLES WHERE TABLE_NAME='" + stage.name + "'")
    require(len(info) == 1, "Staging table missing or ambiguous")
    schema, table = map(int, info[0])
    triggers = db.scalar(f"SELECT COUNT(*) FROM USER_TRIGGERS WHERE SCHEMA_ID={schema} AND OBJ_ID={table}")
    require(int(triggers) == 0, "Unexpected staging trigger")
    return [schema, table]


def check_stage(db, d, t, state, names):
    require(db.key == "xugu" and not d.data_only and t.rows > LIMIT and state.get("phase") == "stage_ready",
            "Uncertain staging DDL or commit. Inspect the job before continuing.")
    stage = stage_of(t, state)
    require(t.name.lower() not in names and stage.name.lower() not in d.tables and
            names.get(stage.name.lower()) == stage.name, "Target or staging table changed")
    require(0 <= state["rows"] <= t.rows and identity(db, stage) == state["stage_id"],
            "Staging identity changed")
    meta = db.columns(d, stage)
    require(db.shape(d, stage, meta) == state["shape"], "Staging schema drift")
    live = db.totals(d, stage, meta)
    require(live == state["totals"] and live[0] == state["rows"], "Staging data drift")
    return stage, meta


def load(db, d, t, k, journal, state, options, progress, batches, indexes):
    require(db.key == "xugu" and not d.data_only and t.rows > LIMIT, "Staging unavailable")
    names = db.names()
    if not state:
        name = "DBT_" + secrets.token_hex(12).upper()
        require(k not in names and name.lower() not in names and name.lower() not in d.tables,
                "Unexpected object before staging")
        stage = replace(t, name=name)
        journal.record(k, state, "stage_creating", immediate=True, stage=name, rows=0)
        db.execute(t.create(db.qualified(d, name)))
        db.commit()
        meta = db.columns(d, stage)
        require(db.count(d, stage) == 0, "Staging table is not empty")
        journal.update(k, state, "stage_ready", _immediate=True, rows=0, totals=Totals(meta).result(),
                       shape=db.shape(d, stage, meta), stage_id=identity(db, stage))
    else:
        stage, meta = check_stage(db, d, t, state, names)

    dest = db.qualified(d, stage.name)
    sql = ("INSERT INTO " + dest + " (" + ",".join(map(d.q, t.columns)) + ") VALUES (" +
           ",".join(["?"] * len(t.columns)) + ")")
    src = Totals(meta)
    with closing(d.rows(t)) as source:
        for row in islice(source, state["rows"]):
            src.add(row)
        require(src.result() == state["totals"], "Staged prefix does not match this backup")
        while src.count < t.rows:
            end = min(src.count + LIMIT, t.rows)
            portion = islice(source, end - src.count)
            try:
                with closing(batches(portion, src, options.batch_size)) as chunk:
                    with closing(db.write(sql, meta, chunk)) as writes:
                        for n in writes:
                            progress(n)
                require(src.count == end, "Staged data ended early")
                journal.record(k, state, "stage_committing", immediate=True)
            except BaseException:
                db.rollback()
                raise
            # A failure between these durable markers is never retried automatically.
            db.commit()
            journal.update(k, state, "stage_ready", _immediate=True, rows=end, totals=src.result())
        require(next(source, None) is None, "Unexpected rows after end of table")
    require(identity(db, stage) == state["stage_id"] and db.shape(d, stage, meta) == state["shape"],
            "Staging table changed during restore")
    require(db.totals(d, stage, meta) == src.result(), "Staged contents differ from the backup")
    journal.record(k, state, "stage_publishing", immediate=True)
    for ddl in indexes(db, d, stage):
        db.execute(ddl)
    db.commit()
    require(k not in db.names() and identity(db, stage) == state["stage_id"],
            "Publication target changed")
    db.execute("ALTER TABLE " + dest + " RENAME TO " + d.q(t.name))
    db.commit()
    final = db.columns(d, t)
    require(final == meta and db.count(d, t) == t.rows, "Published table differs from staging")
    state.pop("stage", None)
    state.pop("stage_id", None)
    journal.update(k, state, "done", _immediate=True, rows=t.rows, shape=db.shape(d, t, final), totals=src.result())
