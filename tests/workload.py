"""Generate a deterministic benchmark file. No database connection or credentials."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"engine"))
from catalog import PROFILES


def generate(path,engine,rows=60000,tables=12,group=1,width=0):
    if engine not in PROFILES or not 1<=rows<=100_000_000 or not 4<=tables<=100_000:
        raise ValueError("Invalid database type, row count or table count")
    if not 1<=group<=1000 or not 0<=width<=300:
        raise ValueError("Invalid INSERT size or text length")
    if path.suffix.lower()!='.sql':
        raise ValueError("Choose a new .sql file")
    if engine not in {'oceanbase-mysql','mysql','mariadb','tdsql','postgresql','sqlite','sqlserver','h2'} and group!=1:
        raise ValueError("Use one row per statement for this dialect")
    profile=PROFILES[engine]
    text={'oracle':'VARCHAR2','tsql':'NVARCHAR'}.get(profile.family,'VARCHAR')
    quote='N' if engine=='sqlserver' else ''
    ob=engine=='oceanbase-mysql'
    counts=[rows]+[min(175,rows//20)]*3+[0]*(tables-4)
    if width and tables>=504:
        for i in range(4,tables,5):
            counts[i]=4

    def values(i):
        extra=(f'{i*1234567:012d}数据块'*24)[:width] if width else ''
        label="NULL" if i%17==0 else f"{quote}'示例;O''Brien {i}{extra}'"
        return f"({i},{label},{i}.125)"

    with path.open('x',encoding='utf8',newline='\n') as out:
        for i,size in enumerate(counts):
            name=f'benchmark_t{i}'
            index=f', KEY ix_{name} (label)' if ob and not i else ''
            out.write(f'CREATE TABLE {name} (id INTEGER NOT NULL,label {text}({90+width}),qty DECIMAL(14,3), PRIMARY KEY (id){index});\n')
            for start in range(1,size+1,group):
                block=','.join(values(j) for j in range(start,min(size+1,start+group)))
                out.write(f'INSERT INTO {name} VALUES {block};\n')
            if not ob and not i:
                out.write(f'CREATE INDEX ix_{name} ON {name}(label);\n')
    return counts


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine',choices=sorted(PROFILES))
    parser.add_argument('output',type=Path)
    parser.add_argument('--rows',type=int,default=60_000,help='rows in the largest table')
    parser.add_argument('--tables',type=int,default=12)
    parser.add_argument('--group',type=int,default=1,help='rows per INSERT')
    parser.add_argument('--width',type=int,default=0,help='additional characters in non-null labels')
    a=parser.parse_args()
    counts=generate(a.output,a.engine,a.rows,a.tables,a.group,a.width)
    print(f'{len(counts):,} tables | {sum(counts):,} rows | {a.output.stat().st_size:,} bytes')
    print('Largest table checks (count, SUM(id), count(label)):',a.rows,a.rows*(a.rows+1)//2,a.rows-a.rows//17)


if __name__=='__main__':
    main()
