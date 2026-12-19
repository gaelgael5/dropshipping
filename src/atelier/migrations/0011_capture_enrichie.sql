-- Capture enrichie : ce que l'extension lit sur la page de l'article.
-- Uniquement des AJOUTS (ticket : changer le sens d'une colonne existante se demande).

-- Composition : propriété de l'article, donc de la candidate.
ALTER TABLE candidates
    ADD COLUMN composition text;

-- Faits du FOURNISSEUR, donc portés par le lien d'achat. La boutique affichée n'est
-- pas versée dans candidates.brand : celle-ci est la marque qu'on mettra en vente,
-- pas le vendeur du site d'achat.
ALTER TABLE purchase_links
    ADD COLUMN site_item_id text,
    ADD COLUMN shop_name    text,
    -- [{"label": "M", "available": true, "ships_from": "FR"}, ...] : disponibilité et
    -- origine par taille, que available_sizes (simple liste) ne sait pas porter.
    ADD COLUMN size_offers  jsonb;

-- Une ligne par capture qui a créé une candidate : provenance et données brutes.
-- Raison (ticket) : quand un adaptateur sera corrigé, retrouver les captures
-- produites par une version fautive.
CREATE TABLE captures (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    candidate_id      bigint NOT NULL REFERENCES candidates (id) ON DELETE CASCADE,
    capturer_id       bigint NOT NULL REFERENCES capturers (id) ON DELETE RESTRICT,
    extension_version text,
    adapter_name      text,
    adapter_version   text,
    missing_fields    text[] NOT NULL DEFAULT '{}',
    -- Conservées telles quelles : jamais relues pour décider, seulement pour enquêter.
    raw               jsonb,
    -- Champs reçus mais mal formés, écartés sans faire échouer la capture.
    ignored_fields    jsonb NOT NULL DEFAULT '[]',
    rejected_photos   jsonb NOT NULL DEFAULT '[]',
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX captures_candidate_id_idx ON captures (candidate_id);
CREATE INDEX captures_adapter_idx ON captures (adapter_name, adapter_version);
