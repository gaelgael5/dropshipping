-- Genre du mannequin (demande de Gael du 20 décembre 2026) : femme ou homme. Nullable
-- pour les références déposées avant cette version, à renseigner depuis la page.
ALTER TABLE reference_photos ADD COLUMN gender text CHECK (gender IN ('femme', 'homme'));
