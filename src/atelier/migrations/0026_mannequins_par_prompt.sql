-- Mannequins gérés par prompt, défaut par genre, genre de l'article (décisions de Gael
-- des 20 et 21 décembre 2026).

-- Modèles de génération : un prompt de mannequin (nom, genre, description) qu'on garde
-- pour générer autant de photos qu'on veut ; ses photos lui restent rattachées.
CREATE TABLE mannequin_templates (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
    gender      text NOT NULL CHECK (gender IN ('femme', 'homme')),
    description text NOT NULL CHECK (length(btrim(description)) BETWEEN 3 AND 1000),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX mannequin_templates_name_key ON mannequin_templates (lower(name));

-- RESTRICT : un modèle qui a produit des photos ne disparaît pas en les orphelinant ;
-- on supprime d'abord ses photos (celles qui n'ont pas servi).
ALTER TABLE reference_photos
    ADD COLUMN template_id bigint REFERENCES mannequin_templates (id) ON DELETE RESTRICT;

-- Un mannequin par défaut PAR GENRE (au lieu d'un seul pour tous) ; un défaut a
-- forcément un genre.
DROP INDEX reference_photos_one_default_idx;
UPDATE reference_photos SET is_default = false WHERE is_default AND gender IS NULL;
CREATE UNIQUE INDEX reference_photos_default_per_gender
    ON reference_photos (gender) WHERE is_default;
ALTER TABLE reference_photos
    ADD CONSTRAINT reference_photos_default_has_gender CHECK (NOT is_default OR gender IS NOT NULL);

-- Genre de l'article sur la fiche master : choisit le mannequin par défaut.
ALTER TABLE candidates ADD COLUMN gender text CHECK (gender IN ('femme', 'homme', 'mixte'));
