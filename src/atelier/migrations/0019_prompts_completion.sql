-- Prompts IA et complétion de la fiche master (décisions de Gael du 20 décembre 2026).
-- Le prompt ne porte que des CONSIGNES : le format de sortie est fixé par l'atelier,
-- pour que chaque réponse soit contrôlée avant d'écrire quoi que ce soit.

CREATE TABLE prompts (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX prompts_name_key ON prompts (lower(name));

-- Versions : une nouvelle version n'efface jamais les précédentes (on revient en
-- arrière en réactivant une ancienne). Une seule version active par prompt.
CREATE TABLE prompt_versions (
    prompt_id    bigint NOT NULL REFERENCES prompts (id) ON DELETE CASCADE,
    version      integer NOT NULL CHECK (version >= 1),
    instructions text NOT NULL CHECK (length(btrim(instructions)) BETWEEN 1 AND 20000),
    note         text,
    is_active    boolean NOT NULL DEFAULT false,
    created_by   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    PRIMARY KEY (prompt_id, version)
);
CREATE UNIQUE INDEX prompt_versions_one_active ON prompt_versions (prompt_id) WHERE is_active;

-- Un site (hôte) a au plus un prompt de complétion, associé là où vit son paramétrage
-- de lecture. RESTRICT : un prompt utilisé par un site ne disparaît pas en silence.
CREATE TABLE site_prompts (
    host       text PRIMARY KEY,
    prompt_id  bigint NOT NULL REFERENCES prompts (id) ON DELETE RESTRICT,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Complétion par l'IA d'une candidate créée par l'analyse d'une page : suivie sur la
-- page poussée (même motif que l'analyse : essai numéroté, reprise, garde d'écriture).
ALTER TABLE pushed_pages
    ADD COLUMN completion_status text
        CHECK (completion_status IN ('en_attente', 'en_cours', 'faite', 'erreur')),
    ADD COLUMN completion_attempt integer NOT NULL DEFAULT 0,
    ADD COLUMN completion_detail text,
    ADD COLUMN completion_started_at timestamptz,
    ADD COLUMN completed_at timestamptz,
    -- Ce que l'IA a proposé et ce qui a été écrit : traçabilité de chaque complétion.
    ADD COLUMN completion_result jsonb;
CREATE INDEX pushed_pages_completion_idx ON pushed_pages (completion_status)
    WHERE completion_status IN ('en_attente', 'en_cours');

-- Texte source lu sur la page (description et caractéristiques du site) : il nourrit
-- l'IA, il ne remplace jamais la description master (rédigée en français).
ALTER TABLE candidates ADD COLUMN source_text text;
-- Titre tel que lu sur la page : tant que le titre de la fiche lui est identique, il n'a
-- pas été retouché à la main, et l'IA peut le remplacer par sa version française.
ALTER TABLE candidates ADD COLUMN source_title text;
