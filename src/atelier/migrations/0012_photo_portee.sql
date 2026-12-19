-- Génération de la photo portée : ordre des fournisseurs, traitements, entrées des photos.

-- Ordre des fournisseurs par usage : rang 1 = principal, rang 2 = repli. Aucune ligne
-- n'est insérée ici : le choix du principal revient à Gael (ticket : ne pas le décider
-- sans lui), et la génération est refusée tant qu'il n'est pas fait.
CREATE TABLE ai_provider_order (
    usage         text NOT NULL CHECK (usage IN ('image', 'texte')),
    rank          smallint NOT NULL CHECK (rank IN (1, 2)),
    provider_name text NOT NULL REFERENCES ai_providers (name) ON DELETE CASCADE,
    PRIMARY KEY (usage, rank),
    UNIQUE (usage, provider_name)
);

CREATE TABLE generation_jobs (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    candidate_id    bigint NOT NULL REFERENCES candidates (id) ON DELETE CASCADE,
    status          text NOT NULL DEFAULT 'en_attente'
                    CHECK (status IN ('en_attente', 'en_cours', 'reussi', 'erreur', 'expire')),
    -- Entrées figées à la demande : le traitement produit ce qui a été demandé, même si
    -- la catégorie ou la référence par défaut changent entre-temps.
    reference_id    bigint NOT NULL REFERENCES reference_photos (id) ON DELETE RESTRICT,
    source_photo_id bigint REFERENCES candidate_photos (id) ON DELETE SET NULL,
    prompt          text NOT NULL CHECK (length(btrim(prompt)) > 0),
    -- Incrémenté à chaque prise en main : l'écriture du résultat exige la même valeur,
    -- ce qui écarte le résultat tardif d'une tentative expirée ou reprise.
    attempt         integer NOT NULL DEFAULT 0,
    error           text,
    -- Détail des essais (fournisseur, classe d'erreur, message) : sans clef, jamais.
    tries           jsonb NOT NULL DEFAULT '[]',
    created_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz
);

CREATE INDEX generation_jobs_pending_idx ON generation_jobs (id) WHERE status = 'en_attente';
CREATE INDEX generation_jobs_candidate_idx ON generation_jobs (candidate_id);

-- Entrées de génération portées par la photo elle-même (ticket : une photo générée
-- sans ses entrées n'est pas rejouable). Fournisseur, modèle et prompt sont COPIÉS en
-- texte : une configuration supprimée ou un prompt de catégorie modifié ne doivent pas
-- effacer ce qui a réellement produit l'image.
ALTER TABLE candidate_photos
    ADD COLUMN generation_job_id bigint UNIQUE REFERENCES generation_jobs (id) ON DELETE SET NULL,
    ADD COLUMN reference_id      bigint REFERENCES reference_photos (id) ON DELETE RESTRICT,
    -- SET NULL : supprimer un visuel est un geste volontaire qui ne doit pas être bloqué
    -- par les photos qu'il a servi à produire ; le rejeu demandera alors un autre visuel.
    ADD COLUMN source_photo_id   bigint REFERENCES candidate_photos (id) ON DELETE SET NULL,
    ADD COLUMN prompt            text,
    ADD COLUMN provider          text,
    ADD COLUMN provider_model    text,
    ADD CONSTRAINT candidate_photos_generated_inputs CHECK (
        kind <> 'generee'
        OR (reference_id IS NOT NULL AND prompt IS NOT NULL AND provider IS NOT NULL
            AND provider_model IS NOT NULL)
    );
