-- Paramétrages de lecture, par hôte (site d'achat), écrits par un agent via MCP.
-- Versionnés : une nouvelle version n'efface jamais la précédente, et une seule
-- version est active par hôte (c'est elle qu'applique le service d'analyse).
CREATE TABLE reading_configs (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    host       text NOT NULL CHECK (host = lower(host) AND length(host) BETWEEN 1 AND 253),
    version    integer NOT NULL CHECK (version >= 1),
    config     jsonb NOT NULL,
    note       text,
    is_active  boolean NOT NULL DEFAULT false,
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    UNIQUE (host, version)
);

-- Un seul paramétrage actif par hôte, garanti par la base et non par le code.
CREATE UNIQUE INDEX reading_configs_one_active_idx ON reading_configs (host) WHERE is_active;
