-- Fixture data for `just smoke-pg-upgrade` (scripts/rehearse_pg_upgrade.py), loaded under v18.6.1
-- after schema-init has created the real schema. psql -v rows=N: N Discogs releases and artists,
-- N/2 masters, N/4 labels, N/2 MusicBrainz artists and releases, N/10 artist embeddings, N/2 text
-- probe rows. Deterministic, so every run at one scale holds the same bytes. Inserts go through the
-- real tables, so the schema's own triggers fill the search side tables and their GIN text indexes.
\set ON_ERROR_STOP on
SET maintenance_work_mem = '256MB';

-- Discogs entities: the shape the SQL loader writes (data_id, hash, data).
INSERT INTO public.artists (data_id, hash, data)
SELECT g::text, md5('artist' || g), jsonb_build_object(
    'id', g, 'name', 'Artist ' || g || ' ' || substr(md5('a' || g), 1, 10),
    'realname', initcap(substr(md5('r' || g), 1, 8)) || ' ' || initcap(substr(md5('s' || g), 1, 9)),
    'profile', repeat(md5('p' || g) || ' ', 6),
    'namevariations', jsonb_build_array('Artist ' || g, 'The Artist ' || g))
FROM generate_series(1, :rows) g;

INSERT INTO public.labels (data_id, hash, data)
SELECT g::text, md5('label' || g), jsonb_build_object('id', g, 'name', 'Label ' || g || ' Records', 'profile', repeat(md5('l' || g) || ' ', 4))
FROM generate_series(1, greatest(:rows / 4, 1)) g;

INSERT INTO public.masters (data_id, hash, data)
SELECT g::text, md5('master' || g), jsonb_build_object(
    'id', g, 'title', (ARRAY['Blue', 'Night', 'Echoes', 'Kind of', 'Selected', 'Ambient', 'Rhythm', 'Sound'])[1 + g % 8] || ' ' || g,
    'year', (1950 + g % 75)::text, 'main_release', g)
FROM generate_series(1, greatest(:rows / 2, 1)) g;

INSERT INTO public.releases (data_id, hash, data)
SELECT g::text, md5('release' || g), jsonb_build_object(
    'id', g,
    'title', (ARRAY['Blue', 'Night', 'Echoes', 'Kind of', 'Selected', 'Ambient', 'Rhythm', 'Sound'])[1 + g % 8] || ' ' || g || ' ' || substr(md5('t' || g), 1, 6),
    'year', (1950 + g % 75)::text, 'country', (ARRAY['US', 'UK', 'DE', 'JP', 'FR'])[1 + g % 5],
    'master_id', 1 + g % greatest(:rows / 2, 1),
    'artists', jsonb_build_array(jsonb_build_object('id', 1 + g % :rows, 'name', 'Artist ' || (1 + g % :rows))),
    'labels', jsonb_build_array(jsonb_build_object('id', 1 + g % greatest(:rows / 4, 1), 'catno', 'CAT-' || g)),
    'genres', jsonb_build_array((ARRAY['Electronic', 'Jazz', 'Rock', 'Funk / Soul'])[1 + g % 4]),
    'tracklist', (SELECT jsonb_agg(jsonb_build_object('position', t, 'title', 'Track ' || t || ' ' || substr(md5(g || '-' || t), 1, 12)))
                  FROM generate_series(1, 8) t))
FROM generate_series(1, :rows) g;

-- MusicBrainz schema.
INSERT INTO musicbrainz.artists (mbid, name, sort_name, type, discogs_artist_id, data)
SELECT md5('mb-artist' || g)::uuid, 'Artist ' || g, 'Artist, ' || g, 'Person', g, jsonb_build_object('mbid', md5('mb-artist' || g)::uuid, 'score', g % 100)
FROM generate_series(1, greatest(:rows / 2, 1)) g;

INSERT INTO musicbrainz.releases (mbid, name, status, discogs_release_id, data)
SELECT md5('mb-release' || g)::uuid, 'Release ' || g, 'Official', g, jsonb_build_object('barcode', lpad(g::text, 12, '0'))
FROM generate_series(1, greatest(:rows / 2, 1)) g;

-- pgvector: halfvec(128) embeddings and the ADR 0013 HNSW index (m 16, ef_construction 64).
INSERT INTO public.artist_embeddings (artist_id, model_version, embedding, source_dump_id, source_dump_date)
SELECT g::text, 'rehearsal-v1',
    (SELECT array_agg(sin(g * 0.7 + i * 1.3)::real ORDER BY i) FROM generate_series(1, 128) i)::halfvec(128),
    'rehearsal', DATE '2026-11-01'
FROM generate_series(1, greatest(:rows / 10, 1)) g;
CREATE INDEX IF NOT EXISTS idx_artist_embeddings_embedding_hnsw
    ON public.artist_embeddings USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64);

-- Text indexes whose order depends on the collation (en_US.UTF-8, musl): mixed scripts, case and
-- accents, under btree on t and lower(t) and a trigram GIN index, as the postgres repo's collation
-- probe does. The rehearsal also writes one row here after cutover to show a rollback loses it.
CREATE TABLE public.pg_upgrade_rehearsal_text (id integer PRIMARY KEY, t text NOT NULL);
INSERT INTO public.pg_upgrade_rehearsal_text
SELECT g, (ARRAY['Édith', 'edith', 'Zoë', 'zoe', 'Ångström', 'Øresund', 'straße', 'STRASSE', 'Ça', 'ça', 'Ñandú', 'Δέλτα', 'Москва',
                 '東京', 'ﬁnal', 'a-b', 'a b', 'ab', '_x', '10', '9'])[1 + g % 21] || ' ' || substr(md5('x' || g), 1, 8)
FROM generate_series(1, greatest(:rows / 2, 1)) g;
CREATE INDEX pg_upgrade_rehearsal_text_t ON public.pg_upgrade_rehearsal_text (t);
CREATE INDEX pg_upgrade_rehearsal_text_lower ON public.pg_upgrade_rehearsal_text (lower(t));
CREATE INDEX pg_upgrade_rehearsal_text_trgm ON public.pg_upgrade_rehearsal_text USING gin (t gin_trgm_ops);

ANALYZE;
