# Araç profil davranış tablosu

`profile` (`compact | standard | full`) yalnızca **ne kadar ayrıntı** döneceğini belirler.
Provenance hiçbir profilde çıkarılmaz: `compact` profilde her öğenin provenance'ı
`format_provenance()` ile tek satırlık kısa biçimde (ör. `[fake_ic.h:1234]`), `standard` ve
`full` profilde yapısal (tüm alanlarıyla) döner. Zarf alanları (`status`, `confidence`,
`profile`, `truncated`, `next_cursor`, `warnings`, `provenance`, `error`) her profilde vardır.

| Araç | compact | standard | full |
|---|---|---|---|
| `platform_info` | paket kimliği, cihaz kimliği, kind, access_model, kaynak sayısı, kapsama özeti | + blok listesi, `bus_protocol`, `missing_facts` | + `register_addressing` ve kaynak listesi |
| `register_lookup` | ad, adres, veri genişliği, access_model, match_tier, çatışmalar (alanlar yok) | + access, reset değeri/maskesi, alanlar (pozisyon/genişlik/access/modifiedWriteValues/readAction) | + alanların enumeratedValues ve açıklamaları, dim/cluster/derivedFrom |
| `register_generate_header` | dosya adı, mod, register listesi, içerik (her sabitin üstünde provenance yorumu) | aynı | + derived provenance'ın tam dayanak listesi (compact/standard'da dosya düzeyinde) |
| `doc_search` | chunk_id, rank, match_tier, metin ≈200 karakter (`text_truncated`), ilk `found_by` | + metin ≈600 karakter, tüm found_by, ranking_notes, fusion_score | + tam metin |
| `compile_check` | toolchain başına success + yalnızca hatalar | + uyarılar (bastırma bulguları dahil) | + notlar |
| `static_analyze` | bastırılmamış bulgular, mesaj 120 karakter | + tam mesajlar | + bastırılmış bulgular ve gerekçeleri |
| `memory_profile` | bölge başına kullanılan/toplam | + bölüm (section) dökümü | + en büyük N sembol |
| `protocol_decode` | işlem başına register + değer | + komut, adres, notlar | + ham baytlar ve faz ayrıştırması |
| `model_footprint` | flash/RAM tahmini | + MAC sayısı, desteklenmeyen operatörler | + katman başına döküm |

Faz 3'te ilk altı araç bu tabloya göre implement edildi (Faz 1 taslağından farklar: `compile_check` tam komut
satırı ve süre her profilde provenance/öğe alanı olarak durur; `static_analyze` öğe tipi bulgu olduğu için
`compact` sayım değil kısaltılmış bulgu listesi döner). Son üç araç sonraki fazlarda.
