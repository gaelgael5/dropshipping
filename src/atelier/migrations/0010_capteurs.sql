-- Capteurs : les personnes autorisées à envoyer des captures, chacune avec son jeton.
-- Remplace le jeton statique unique : on sait qui a capturé quoi (base de la
-- rémunération des freelances) et on coupe une personne sans toucher aux autres.

CREATE TABLE capturers (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         text NOT NULL CHECK (name = btrim(name) AND length(name) BETWEEN 1 AND 100),
    -- Empreinte SHA-256 seulement, jamais le jeton : la base est sauvegardée et ses
    -- sauvegardes circulent. NULL = aucun jeton encore attribué (Gael avant amorçage).
    token_hash   bytea UNIQUE,
    -- Début du jeton, pour le reconnaître ; NULL pour le jeton d'origine de Gael, dont
    -- le format est libre et dont quelques caractères aideraient à le deviner.
    token_prefix text,
    -- Le capteur du propriétaire de l'atelier : reçoit le jeton statique d'origine et
    -- les captures faites depuis l'interface. Désigné par ce drapeau, pas par son nom,
    -- pour qu'un renommage ne casse ni l'amorçage ni l'attribution.
    is_owner     boolean NOT NULL DEFAULT false,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    disabled_at  timestamptz
);

-- Unicité du nom sans tenir compte de la casse : « Gael » et « gael » désigneraient la
-- même personne dans le compteur des captures.
CREATE UNIQUE INDEX capturers_name_key ON capturers (lower(name));
CREATE UNIQUE INDEX capturers_single_owner ON capturers (is_owner) WHERE is_owner;

INSERT INTO capturers (name, is_owner) VALUES ('Gael', true);

-- Attribution : nullable, car une candidate ou un lien peuvent naître hors capture
-- (lien ajouté sur la fiche, création par un agent). ON DELETE RESTRICT : un capteur
-- ne se supprime pas, il se désactive, et ses captures restent à son nom.
ALTER TABLE candidates
    ADD COLUMN captured_by bigint REFERENCES capturers (id) ON DELETE RESTRICT,
    ADD COLUMN captured_at timestamptz;
ALTER TABLE purchase_links
    ADD COLUMN captured_by bigint REFERENCES capturers (id) ON DELETE RESTRICT,
    ADD COLUMN captured_at timestamptz;

-- Tout ce qui existe avant les capteurs a été capturé par Gael, seul utilisateur jusque-là.
UPDATE candidates SET captured_by = (SELECT id FROM capturers WHERE is_owner),
                      captured_at = created_at;
UPDATE purchase_links SET captured_by = (SELECT id FROM capturers WHERE is_owner),
                          captured_at = created_at;

CREATE INDEX candidates_captured_by_idx ON candidates (captured_by, captured_at);
