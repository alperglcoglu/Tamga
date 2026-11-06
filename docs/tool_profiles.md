# Araç profil davranış tablosu

`profile` (`compact | standard | full`) yalnızca **ne kadar ayrıntı** döneceğini belirler.
Provenance hiçbir profilde çıkarılmaz: `compact` profilde her öğenin provenance'ı
`format_provenance()` ile tek satırlık kısa biçimde (ör. `[fake_ic.h:1234]`), `standard` ve
`full` profilde yapısal (tüm alanlarıyla) döner. Zarf alanları (`status`, `confidence`,
`profile`, `truncated`, `next_cursor`, `warnings`, `provenance`, `error`) her profilde vardır.

| Araç | compact | standard | full |
|---|---|---|---|
| `platform_info` | paket kimliği, cihaz kimliği, kind, access_model | + blok listesi, kaynak sayısı, kapsama özeti | + tüm `DeviceDefinition` alanları (register_addressing, bus_protocol, memory_regions) ve kaynak listesi |
| `register_lookup` | ad, adres, veri genişliği, match_tier, çatışma var/yok | + access, reset değeri/maskesi, alan adları + pozisyon/genişlik | + alan access/modifiedWriteValues/readAction/enumeratedValues, dim/cluster/derivedFrom, çatışmaların tüm değerleri |
| `register_generate_header` | dosya adı, mod, register listesi, içerik | + register başına kaynak satırı (yorum olarak) | + üretim kuralları (derived provenance'ın tam dayanak listesi) |
| `doc_search` | chunk_id, rank, match_tier, kısa alıntı (~200 karakter) | + bölüm/tablo, found_by, ranking_notes, source_confidence | + tam metin, provider_score/rank, fusion_score |
| `compile_check` | toolchain başına success + hata sayısı | + hatalar ve uyarılar (dosya:satır:mesaj) | + notlar, tam komut satırı, süre |
| `static_analyze` | analizör başına bulgu sayısı (şiddete göre) | + bulgular (kural, dosya:satır, mesaj) | + bastırılmış bulgular ve gerekçeleri |
| `memory_profile` | bölge başına kullanılan/toplam | + bölüm (section) dökümü | + en büyük N sembol |
| `protocol_decode` | işlem başına register + değer | + komut, adres, notlar | + ham baytlar ve faz ayrıştırması |
| `model_footprint` | flash/RAM tahmini | + MAC sayısı, desteklenmeyen operatörler | + katman başına döküm |

Not: Faz 1'de hiçbir aracın gövdesi yoktur; bu tablo Faz 3+ implementasyonlarının uyacağı
sözleşmedir.
