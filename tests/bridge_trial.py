"""Exercise both JDBC transports against the same disposable H2 or Derby database."""
from contextlib import closing
from decimal import Decimal
from unittest.mock import patch

import connections
from export_source import jdbc_rows


def exercise_bridge(db):
    assert db.key in ('h2','derby') and not db.can_clone
    assert connections._BATCH_IO is not None, 'Missing bundled JDBC batch helper'
    binary='VARBINARY(32)' if db.key=='h2' else 'VARCHAR(32) FOR BIT DATA'
    db.execute('CREATE TABLE transport_check (i INTEGER PRIMARY KEY, txt VARCHAR(120), '
               'v DECIMAL(30,9), b BOOLEAN, d DATE, t TIME, stamp TIMESTAMP, payload '+binary+')')
    meta=[('i','INTEGER',4),('txt','VARCHAR',12),('v','DECIMAL',3),('b','BOOLEAN',16),
          ('d','DATE',91),('t','TIME',92),('stamp','TIMESTAMP',93),('payload','VARBINARY',-3)]
    sql='INSERT INTO transport_check VALUES (?,?,?,?,?,?,?,?)'
    read='SELECT * FROM transport_check ORDER BY i'
    rows=[]
    for i in range(2081):
        txt=['英文;双引号"\\', "O'Brien\n\r\t\b", '𠀋🌱\u0000e\u0301', '', None, '\f\u001f\u007f\u00ff\u2028中'][i%6]
        rows.append((i,txt,None if i%7==0 else Decimal('-98765432109876543210.000000125'),
                     None if i%3==0 else bool(i%2),'2024-02-29','16:32:02','2024-02-29T16:32:02.012345',
                     None if i%11==0 else bytes((0,128,255,i%256))))

    def materialize():
        with closing(db.conn.createStatement()) as statement, closing(statement.executeQuery(read)) as rs:
            return list(jdbc_rows(rs,meta))
    assert list(db.write(sql,meta,[rows]))==[len(rows)]
    batched=materialize()
    reference=connections.Totals(meta)
    for row in batched:
        reference.add(row)
    with closing(db.conn.createStatement()) as stmt, closing(stmt.executeQuery(read)) as rs:
        assert connections.jdbc_batch.totals(connections._BATCH_IO,rs,reference.types)==reference.result()
    with patch.object(connections,'_BATCH_IO',None):
        assert batched==materialize(), 'Batch reader changed JDBC results'
        db.execute('DELETE FROM transport_check')
        assert list(db.write(sql,meta,[rows]))==[len(rows)]
        assert batched==materialize(), 'Batch binder changed JDBC values'
    assert len(batched)==len(rows)
    for original,record in zip(rows,batched):
        assert original[0:4]==tuple(record[0:4]) and record[-1]==original[-1]
    db.rollback()
    print('PASS',db.key,'JDBC transports, NULLs, Unicode, exact decimals, booleans, temporal and binary values')
