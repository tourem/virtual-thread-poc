-- Schéma simple pour le benchmark.
-- Une table 'orders' avec 10 000 lignes pour avoir de quoi piocher au hasard.

CREATE TABLE IF NOT EXISTS orders (
    id       BIGINT PRIMARY KEY,
    customer VARCHAR(100) NOT NULL,
    amount   NUMERIC(10,2) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO orders (id, customer, amount)
SELECT
    g,
    'Customer-' || g,
    (random() * 1000)::numeric(10,2)
FROM generate_series(1, 10000) AS g
ON CONFLICT (id) DO NOTHING;

-- Augmenter le max_connections pour ne pas être le goulot
-- (équivalent de postgres.conf max_connections)
-- Note : cette valeur est aussi paramétrable via la commande docker
