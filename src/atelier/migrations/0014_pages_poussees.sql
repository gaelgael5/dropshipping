-- Pages poussées depuis l'extension (clic droit → « Pousser sur le site ») : la page
-- complète et ses images, stockées TELLES QUELLES. Aucune candidate n'est créée à la
-- réception : c'est le service d'analyse qui s'en chargera (ticket à part).

CREATE TABLE pushed_pages (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    capturer_id       bigint NOT NULL REFERENCES capturers (id) ON DELETE RESTRICT,
    url               text NOT NULL,
    host              text NOT NULL,
    title             text,
    extension_version text,
    -- Le document vit sur le volume (il peut peser plusieurs Mo) ; la base ne porte
    -- que son chemin relatif, comme pour les photos.
    html_path         text NOT NULL UNIQUE CHECK (html_path NOT LIKE '/%' AND html_path NOT LIKE '%..%'),
    html_bytes        integer NOT NULL,
    -- Empreinte du document : le même envoi rejoué (coupure réseau, double geste)
    -- par le même capteur n'est stocké qu'une fois.
    content_sha256    text NOT NULL,
    pushed_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (capturer_id, content_sha256)
);

CREATE INDEX pushed_pages_host_idx ON pushed_pages (host, pushed_at DESC);

CREATE TABLE pushed_page_images (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    page_id      bigint NOT NULL REFERENCES pushed_pages (id) ON DELETE CASCADE,
    position     integer NOT NULL CHECK (position >= 0),  -- ordre d'apparition dans la page
    source_url   text NOT NULL,                            -- adresse de l'image dans la page
    file_path    text NOT NULL UNIQUE CHECK (file_path NOT LIKE '/%' AND file_path NOT LIKE '%..%'),
    width        integer NOT NULL,
    height       integer NOT NULL,
    UNIQUE (page_id, position)
);
