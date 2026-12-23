SELECT count(*) || '-' || coalesce(md5(string_agg(items::text, E'\n' ORDER BY id)), 'empty') FROM items
