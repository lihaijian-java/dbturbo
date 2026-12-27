"""Checked batch transport for the bundled JDBC runtime."""
from decimal import Decimal
import hashlib
import json

from dump import require


def helper_path():
    # Source-only and previous developer runtimes keep the per-field adapter.
    try:
        from build_info import BRIDGE_SHA
    except ImportError:
        return None
    from runtime import BASE
    jar=BASE/'assets/bridge.jar'
    require(jar.resolve()==jar and jar.is_file() and
            hashlib.sha256(jar.read_bytes()).hexdigest()==BRIDGE_SHA,
            "JDBC batch helper missing or changed")
    return str(jar)


def bind_fields(rows,plan,field):
    """Preserve the ordinary JDBC binder's exact precedence, nulls and types."""
    out=[]
    add=out.append
    for row in rows:
        require(len(row)==len(plan),"Unexpected row shape")
        for v,(_,jdbc_type,k,unicode) in zip(row,plan):
            tv=type(v)
            if v is None:
                add(None)
            elif tv is bytes:
                add('X'+v.hex())
            elif tv is bool:
                add('B1' if v else 'B0')
            elif tv is Decimal or tv is int:
                add('N'+str(v))
            elif jdbc_type==91:
                add('D'+v)
            elif jdbc_type==92:
                add('T'+v)
            elif jdbc_type==93:
                add('Z'+(v.replace('T',' ') if len(v)>10 else v+' 00:00:00'))
            elif k=='number':
                add('N'+v)
            elif k=='boolean':
                add('B1' if field(v,k) else 'B0')
            elif k=='bytes':
                add('X'+field(v,k))
            else:
                add(('U' if unicode else 'S')+v)
    return out


def totals(helper,rs,types):
    codes={'bytes':'X','number':'N','boolean':'B','date':'D'}
    kinds=''.join(codes.get(k,'S') for k in types)
    count,checksum=helper.totals(rs,kinds)
    require(len(checksum)==64 and all(c in "0123456789abcdef" for c in checksum),
            "Invalid JDBC checksum")
    return [int(count),str(checksum)]


def read_rows(helper,rs,types):
    codes={'bytes':'X','number':'N','boolean':'B'}
    kinds=''.join(codes.get(k,'S') for k in types)
    byte_columns=[i for i,code in enumerate(kinds) if code=='X']
    stream=helper(rs,kinds)
    while (block:=stream.nextBlock()) is not None:
        rows=json.loads(block,parse_float=Decimal,parse_int=Decimal)
        if byte_columns:
            for row in rows:
                for i in byte_columns:
                    if row[i] is not None:
                        row[i]=bytes.fromhex(row[i])
        yield from rows
