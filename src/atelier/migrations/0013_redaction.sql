-- Rédaction assistée : plateformes de vente (et leurs limites), textes par plateforme.

-- Plateformes : des DONNÉES saisies par Gael, pas du code. Aucune n'est insérée ici :
-- la plateforme visée et ses limites ne sont pas encore connues (question ouverte).
-- Même forme d'identifiant que category_platform_mappings.platform.
CREATE TABLE sale_platforms (
    slug            text PRIMARY KEY CHECK (slug ~ '^[a-z0-9][a-z0-9_-]{0,39}$'),
    label           text NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 100),
    title_max       integer NOT NULL CHECK (title_max BETWEEN 10 AND 1000),
    description_max integer NOT NULL CHECK (description_max BETWEEN 50 AND 50000),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Un titre et une description PAR plateforme (ticket : chaque plateforme a ses
-- limites et ses usages). Le titre de la candidate reste celui de la capture.
CREATE TABLE candidate_listings (
    candidate_id   bigint NOT NULL REFERENCES candidates (id) ON DELETE CASCADE,
    -- RESTRICT : retirer une plateforme ne doit pas effacer en silence des textes
    -- travaillés ; l'écran dit pourquoi la suppression est refusée.
    platform_slug  text NOT NULL REFERENCES sale_platforms (slug) ON DELETE RESTRICT,
    title          text,
    description    text,
    -- Provenance de la dernière rédaction assistée (NULL si saisi à la main).
    drafted_by     text,
    drafted_model  text,
    drafted_at     timestamptz,
    updated_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (candidate_id, platform_slug)
);
