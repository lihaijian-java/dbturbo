CREATE TABLE demo_site (id INTEGER PRIMARY KEY, site_name VARCHAR(40));
INSERT INTO demo_site VALUES (1,'云顶站'),(2,'北极星站');
CREATE TABLE demo_observation (id INTEGER PRIMARY KEY, site_id INTEGER, duration DECIMAL(12,2), remark VARCHAR(80));
INSERT INTO demo_observation VALUES (101,1,8000.00,'星系'),(102,1,1250.50,'双星');
INSERT INTO demo_observation VALUES (103,2,1280.00,'月面'),(104,2,469.50,NULL);
CREATE INDEX ix_demo_observation_site ON demo_observation(site_id);
