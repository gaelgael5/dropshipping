-- État d'analyse d'une page poussée. Posé dès maintenant pour que l'agent puisse
-- filtrer les pages (surface MCP) ; c'est le service d'analyse qui le fera avancer.
ALTER TABLE pushed_pages
    ADD COLUMN analysis_status text NOT NULL DEFAULT 'en_attente'
        CHECK (analysis_status IN ('en_attente', 'en_cours', 'site_non_parametre',
                                   'page_modifiee', 'annonce_creee', 'deja_connue', 'erreur'));

CREATE INDEX pushed_pages_status_idx ON pushed_pages (analysis_status, pushed_at DESC);
