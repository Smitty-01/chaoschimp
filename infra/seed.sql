CREATE TABLE flights (
    id text PRIMARY KEY,
    origin varchar(3) NOT NULL CHECK (origin ~ '^[A-Z]{3}$'),
    destination varchar(3) NOT NULL CHECK (destination ~ '^[A-Z]{3}$'),
    available_seats integer NOT NULL CHECK (available_seats >= 0)
);
INSERT INTO flights VALUES ('LAB101', 'BOM', 'DEL', 42);
