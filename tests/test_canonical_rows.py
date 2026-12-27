"""Keep all on-disk row summaries compatible with the original JSON encoding."""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import json
import random
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"engine"))
from connections import Totals, _canonical_row, field
from dump import Stop


class CanonicalRows(unittest.TestCase):
    def test_same_bytes_and_totals_as_original_encoder(self):
        examples=[
            ("INTEGER",[0,-1,1,False,True,2**100,"00023",Decimal("-0.000")]),
            ("VARCHAR",["","''",'"\\\f\t\n',"\0 ~\x7f", "中文;𝄞", "\\x11", "é","e\u0301",
                        "null","true",123,False,Decimal("9.20"),"".join(map(chr,range(256)))]),
            ("DECIMAL",[0,3.125,-1.25,"1.0E+2","-000.250","-0",Decimal("1.200"),Decimal("1E-90")]),
            ("BOOLEAN",[True,False,"true","false","t","f",0,1]),
            ("VARBINARY",[b"",b"\x00\xff",bytes(range(256)),r"\xA0FF"]),
            ("TIMESTAMP",["2026-01-01","2026-01-01T00:00:00.000","2026-06-30T12:34:56.700"]),
        ]
        rng=random.Random(428)
        for width in (1,2,3,6,18,127):
            cols=[examples[i%len(examples)] for i in range(width)]
            meta=[(str(i),tp) for i,(tp,_) in enumerate(cols)]
            actual=Totals(meta)
            expected=0
            for seq in range(120):
                row=tuple(None if seq==0 else rng.choice(options+[None]) for _,options in cols)
                raw=json.dumps([field(x,t) for x,t in zip(row,actual.types)],
                               ensure_ascii=True,separators=(",",":")).encode("utf8")
                self.assertEqual(_canonical_row(actual.encoders,row),raw)
                expected+=int.from_bytes(sha256(raw).digest(),"big")
                self.assertIs(actual.add(row),row)
            self.assertEqual(actual.result(),[120,format(expected%(1<<256),"064x")])

    def test_reject_uncertain_fields_before_counting(self):
        for typ,bad in [("DECIMAL",Decimal("NaN")),("BOOLEAN","maybe"),("BLOB","no hex")]:
            actual=Totals([("x",typ)])
            with self.assertRaises(Stop):
                actual.add((bad,))
            with self.assertRaises(Stop):
                actual.add((None,None))
            self.assertEqual(actual.result(),[0,"0"*64])


if __name__=="__main__":
    unittest.main()
