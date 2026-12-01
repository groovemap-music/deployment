-- Read-only probe for `just smoke-pg-upgrade`: the same lines before the upgrade, after cutover to
-- PostgreSQL 19 and after the rollback to 18, or the rehearsal fails. Text order through the sort,
-- through lower() and through the btree index; trigram and full-text hits through their GIN
-- indexes; pgvector rows and HNSW nearest neighbours through the index.
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
SELECT 'text_sort_md5=' || md5(string_agg(t, E'\n' ORDER BY t, id)) FROM public.pg_upgrade_rehearsal_text WHERE id > 0;
SELECT 'text_lower_md5=' || md5(string_agg(t, E'\n' ORDER BY lower(t), id)) FROM public.pg_upgrade_rehearsal_text WHERE id > 0;
SET enable_seqscan = off;
SET enable_bitmapscan = off;
SELECT 'text_index_md5=' || md5(string_agg(t, E'\n')) FROM (SELECT t FROM public.pg_upgrade_rehearsal_text WHERE id > 0 ORDER BY t) s;
SET enable_bitmapscan = on;
SELECT 'trigram_hits=' || count(*) FROM public.pg_upgrade_rehearsal_text WHERE id > 0 AND t LIKE '%ström%';
SELECT 'release_search_hits=' || count(*) FROM public.release_search WHERE title_tsv @@ to_tsquery('english', 'echoes');
SELECT 'vector_rows=' || count(*) || ' vector_md5=' || md5(string_agg(embedding::text, ',' ORDER BY artist_id)) FROM public.artist_embeddings;
SELECT 'vector_knn=' || string_agg(artist_id, ',') FROM (
    SELECT artist_id FROM public.artist_embeddings
    ORDER BY embedding <=> (SELECT embedding FROM public.artist_embeddings WHERE artist_id = '1') LIMIT 10) s;
SELECT 'post_cutover_rows=' || count(*) FROM public.pg_upgrade_rehearsal_text WHERE id < 0;
