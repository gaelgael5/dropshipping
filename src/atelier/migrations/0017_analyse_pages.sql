-- Analyse des pages poussées : suivi de chaque passage du service d'analyse.
ALTER TABLE pushed_pages
    -- Incrémenté à chaque prise en charge : l'écriture du résultat exige la même
    -- valeur (même garde que la génération de photo portée).
    ADD COLUMN analysis_attempt  integer NOT NULL DEFAULT 0,
    -- Ce que l'écran affiche à côté de l'état : repères manquants, motif d'erreur…
    ADD COLUMN analysis_detail   text,
    ADD COLUMN analysis_started_at timestamptz,
    ADD COLUMN analyzed_at       timestamptz,
    ADD COLUMN reading_version   integer,
    ADD COLUMN candidate_id      bigint REFERENCES candidates (id) ON DELETE SET NULL;

CREATE INDEX pushed_pages_pending_idx ON pushed_pages (id) WHERE analysis_status = 'en_attente';
