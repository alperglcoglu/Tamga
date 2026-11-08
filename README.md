# Tamga

> **Tamga — every register value, stamped with its source.**

*Tamga*, Türk boylarının kökenini ve aidiyetini gösteren mühürdür. Bir hayvanın, bir eşyanın,
bir kayanın üzerine vurulan tamga, onun kime ait olduğunu ve nereden geldiğini söyler.
Bu proje de aynı işi yapar: LLM ajanının verdiği her bilgiye — register adresine, bit
pozisyonuna, bellek kullanımına — **kaynağının damgasını vurur**.

---

## İçindekiler

1. [Amaç ve çözülen problem](#1-amaç-ve-çözülen-problem)
2. [Mimari ve katmanlar](#2-mimari-ve-katmanlar)
3. [Kullanılan teknolojiler](#3-kullanılan-teknolojiler)
4. [Klasör yapısı](#4-klasör-yapısı)
5. [Kurulum ve çalıştırma](#5-kurulum-ve-çalıştırma)
6. [CLI komutları ve örnekler](#6-cli-komutları-ve-örnekler)
7. [Device, platform paketi ve proje farkı](#7-device-platform-paketi-ve-proje-farkı)
8. [Provenance ve sonuç zarfı](#8-provenance-ve-sonuç-zarfı)
9. [RegisterSourceParser, DocumentParser, RegisterDatabase, DocumentIndex ve SearchProvider](#9-registersourceparser-documentparser-registerdatabase-documentindex-ve-searchprovider)
10. [Tool, Hook ve Skill sözleşmeleri](#10-tool-hook-ve-skill-sözleşmeleri)
11. [Test ve doğrulama](#11-test-ve-doğrulama)
12. [Yeni cihaz/MCU ekleme süreci](#12-yeni-cihazmcu-ekleme-süreci)
13. [Faz durumu: mevcut ve planlanan](#13-faz-durumu-mevcut-ve-planlanan)
14. [Kararlar ve gerekçeler](#14-kararlar-ve-gerekçeler)
15. [Açık sorular](#15-açık-sorular)
16. [Doğrulanması gereken dış API noktaları (TODO(verify))](#16-doğrulanması-gereken-dış-api-noktaları-todoverify)

---

## 1. Amaç ve çözülen problem

Gömülü yazılımda bir LLM ajanı register adreslerini, bit pozisyonlarını, SPI komut
kodlarını ve bellek sınırlarını çoğu zaman **ezberden** üretir; bu değerler sessizce yanlış
olabilir. Tamga, ajana **deterministik araçlar** sağlar:

- Doğrulanabilir her bilgi (register adresi, alan, reset değeri, bellek kullanımı) bir
  araçtan gelir ve **zorunlu bir `provenance`** taşır
  (ör. `[fake_ic.h:1234]`, `[FAKE-IC datasheet Rev. Z, s. 56–58, Tablo 30]`).
- Güven seviyesi açıktır: yapısal kaynak → `exact`, PDF'ten alıntı → `cited`, kullanıcı beyanı
  → `user_asserted`, sezgisel analiz → `heuristic`, hesap tahmini → `estimate`.
- Ajanın ürettiği C kodu gerçek derleyicilerle (host gcc, arm-none-eabi-gcc, tiarmclang)
  doğrulanır.
- **Platform eklemek kod yazmak değildir:** mühendis dokümanları bir klasöre atar,
  `tamga platform init` paketi kurar; Core değişmez.

İlk gerçek kullanım: SPI üzerinden erişilen harici bir analog front-end entegresi için platform
bağımsız C sürücüsü. Sistem aynı sözleşmelerle bellek eşlemeli MCU'ları da destekler.

> **Faz 3 tamamlandı; sıradaki Faz 4.** Faz 1 sözleşmeleri ve `check-config`'i; Faz 2 `platform init /
> check / reindex / list`, `search`, kaynak parser'larını (ADI ve CMSIS header, SVD, register_json,
> PDF) ve SQLite FTS5 arama sağlayıcısını; Faz 3 altı aracı (`platform_info`, `register_lookup`,
> `register_generate_header`, `doc_search`, `compile_check`, `static_analyze`), MCP stdio sunucusunu
> (`tamga serve`) ve AD5941 uçtan uca demosunu (`examples/ad5941_demo/`) içerir. Aşağıda her özellik
> **mevcut** veya **planlanan** olarak işaretlidir; bkz. [§13](#13-faz-durumu-mevcut-ve-planlanan).

## 2. Mimari ve katmanlar

```
                ┌────────────────────────────────────────────┐
  Ajan / IDE ──▶│ tools (MCPServer, stdio)  cli (Typer)       │  uygulama katmanı
                └───────────────┬────────────────────────────┘
                                │ yalnızca core sözleşmeleri
                ┌───────────────▼────────────────────────────┐
                │ core: modeller, Protocol'ler, config_loader,│  sözleşme katmanı
                │ fusion, normalizasyon, registry, log        │
                └──────▲─────────────────────▲───────────────┘
        kayıt mekanizması (entry point / dizin taraması)
                ┌──────┴───────────┐   ┌─────┴──────────────┐
                │ sources/registers │   │ sources/documents   │  somut implementasyonlar
                │ sources/documents │   │ search (FTS5, ...)  │  (core bunları import etmez)
                └───────────────────┘   └────────────────────┘
```

### Veri akışı

Teknik dosya anlamlandırma ile arama **ayrı mekanizmalardır**:

```
Register tarafı:
  header / SVD / register_json / vendor_xml
    -> RegisterSourceParser (format başına)
    -> RegisterDefinition'lar
    -> RegisterDatabase

Doküman tarafı:
  PDF (datasheet, reference manual, errata, app note)
    -> DocumentParser (format başına, PdfBackend üzerinden)
    -> DocumentChunk'lar
    -> DocumentIndex
         +-- FTS5 SearchProvider (Faz 2)
         +-- (ileride) Embedding SearchProvider

İki taraf arasındaki TEK bağ:
  RegisterDatabase.identifier_vocabulary()  ──(salt-okunur)──▶  DocumentParser.parse(..., identifiers, ...)
```

Ters yönde bağımlılık yoktur: `SearchProvider` register verisi üretmez, `RegisterSourceParser`
arama yapmaz. PDF tablolarından otomatik register veritabanı çıkarılmaz; PDF yalnızca aranır
ve alıntılanır.

### İmport yönü

`tamga.core` hiçbir platform paketinden, `tamga.sources`, `tamga.search`, `tamga.tools`,
`tamga.hooks`, `tamga.skills` veya `tamga.cli`'dan import yapmaz (test:
`tests/test_architecture.py`). Somut implementasyonlar `tamga.core.registry` ile bulunur.
Core hiçbir somut cihaz adına referans vermez.

## 3. Kullanılan teknolojiler

| Teknoloji | Kullanım amacı | Durum |
|---|---|---|
| Python 3.11+ | Ana dil | mevcut |
| uv | Bağımlılık ve sanal ortam yönetimi | mevcut |
| Pydantic v2 | Tüm sözleşme modelleri, doğrulama | mevcut |
| Typer | İç içe alt komutlu CLI | mevcut |
| PyYAML | `tamga.yaml` ve `platform.yaml` okuma | mevcut |
| packaging | Sürüm aralıkları (`core_api_version`, toolchain sürümü) | mevcut |
| MCP Python SDK (`mcp>=2,<3`, `mcp.server.mcpserver.MCPServer`) | MCP sunucusu; ilk transport stdio | mevcut (6 araç; 3 araç sonraki fazlarda `NOT_IMPLEMENTED` döner) |
| SQLite FTS5 (`sqlite3`) | Doküman araması: metin (unicode61 + BM25), identifier anahtar tablosu, trigram | mevcut |
| pypdfium2 `==5.14.0` / pypdf `>=6,<7` | PDF metni, metadata, outline, sayfa etiketleri (`PdfBackend` arkasında; pypdf yedek backend) | mevcut |
| cmsis-svd `>=0.6,<0.7` | SVD ayrıştırma (derivedFrom, dim, cluster) | parser mevcut (fixture ile test); gerçek SVD paketi Faz 5 |
| pyelftools | ELF bellek profili | planlanan (Faz 6) |
| gcc, arm-none-eabi-gcc, tiarmclang | Derleme doğrulaması (subprocess) | mevcut (`compile_check`; GCC JSON tanılama, clang biçimi metin; tiarmclang TODO(verify)) |
| cppcheck (+ MISRA eklentisi), clang-tidy | Statik analiz (kural kontrolü bulguları) | mevcut (`static_analyze`) |
| ruff, mypy --strict, pytest | Kalite kapıları | mevcut |

PyMuPDF (AGPL) yalnızca alternatif backend olarak not edilmiştir; ticari kullanım ihtimali
nedeniyle izin verici lisanslı kütüphaneler önceliklidir (karşılaştırma:
`src/tamga/sources/documents/pdf_backend.py`).

## 4. Klasör yapısı

```
.
├── pyproject.toml                      Proje meta verisi, bağımlılıklar, ruff/mypy/pytest ayarları.
├── tamga.yaml                          Örnek proje config'i (check-config ile 0 döner).
├── README.md                           Bu belge.
├── docs/
│   └── tool_profiles.md                Araçların compact/standard/full profil davranış tablosu.
├── platforms/
│   ├── example_ic/                     Örnek boş platform paketi iskeleti (tamamen sahte veri).
│   │   ├── platform.yaml               Paket manifesti örneği.
│   │   ├── docs/  headers/  svd/  skills/   Kaynak doküman, header, SVD ve pakete özgü skill klasörleri.
│   │   └── .index/                     (üretilir, git'e girmez) Doküman indeksi ve kapsama raporu.
│   └── ad5941/                         İlk gerçek paket (SPI harici entegre); platform.yaml init ile üretildi.
│       └── headers/ src/ docs/         Vendor header ve sürücü kaynağı git'e girmez (.gitignore); manifest yol + sha256 tutar.
├── examples/
│   └── ad5941_demo/                    Faz 3 uçtan uca demo: proje config'i, port sözleşmesi, register katmanı, chip ID init.
│       ├── tamga.yaml                  Demo projesi (host gcc + arm-none-eabi-gcc, codegen port API'si, analizörler, kurallar).
│       ├── include/                    ad5941_port.h (elle, kaynaklı), ad5941.h; ad5941_regs*.h onaydan sonra run_demo.py üretir.
│       ├── src/ad5941.c                Platform bağımsız register oku/yaz katmanı + ad5941_init (chip ID).
│       ├── test/                       Host'ta çalışan simülasyon portu ve test programı.
│       ├── run_demo.py                 Ajanın araç çağrı dizisini MCP stdio üzerinden tekrarlayan betik (--check).
│       └── (demo_transcript.json)      run_demo.py çıktısı; repoda değil (onaydan sonra üretilir).
├── src/tamga/
│   ├── __init__.py                     Paket kökü; sürümü sabitler modülünden yayınlar.
│   ├── constants.py                    Ürün adı, CLI adı, paket adı, config dosya adı ve sürümlerin tek kaynağı.
│   ├── cli.py                          Typer CLI: check-config, platform init/check/reindex/list, search, serve.
│   ├── core/
│   │   ├── __init__.py                 Core katmanı ve import kuralı açıklaması.
│   │   ├── base.py                     Katı ve değişmez Pydantic temel modeli (TamgaModel).
│   │   ├── enums.py                    Confidence, Profile, ResultStatus, SourceKind, MatchTier vb. ortak enum'lar.
│   │   ├── provenance.py               Dört kökenli provenance birleşimi, Sourced[T] ve tek satır biçimi.
│   │   ├── envelope.py                 Provenance'sız öğe kabul etmeyen sonuç zarfı.
│   │   ├── errors.py                   Hata kodları, ajana yol gösteren hint'ler, ToolError.
│   │   ├── exit_codes.py               CLI çıkış kodları enum'u.
│   │   ├── structured_log.py           Çağrı kimliğiyle ilişkilenen yapılandırılmış JSON log.
│   │   ├── device.py                   MCU ve harici entegre için ortak DeviceDefinition ve BoardDefinition.
│   │   ├── platform_package.py         platform.yaml şeması, kaynak girdisi, kapsama raporu, sürüm aralığı.
│   │   ├── registers.py                Register modeli, çatışma kaydı, RegisterDatabase Protocol'ü.
│   │   ├── register_json.py            Elle yazılan register_json biçimi (datasheet referansı zorunlu).
│   │   ├── documents.py                DocumentChunk (deterministik chunk_id) ve sayfa eşleme raporu.
│   │   ├── identifiers.py              Identifier normalizasyonu, paketten gelen IdentifierRules, eşleşme katmanı.
│   │   ├── lookup_policy.py            Register adı çözümü: kimlik eşleşmesi sonuç, kısmi eşleşme yalnızca aday.
│   │   ├── search.py                   SearchProvider, ProviderHit, filtreler ve DocumentIndex sözleşmesi.
│   │   ├── search_fusion.py            Sağlayıcıdan bağımsız birleştirme (katman + RRF) ve FederatedDocumentIndex.
│   │   ├── parsers.py                  RegisterSourceParser ve DocumentParser Protocol'leri, ayrıştırma raporları.
│   │   ├── registry.py                 Entry point ve dizin taramasıyla ayrı plugin kayıt defterleri.
│   │   ├── tool_names.py               Dokuz MCP aracının adları.
│   │   ├── hooks.py                    Hook event'leri, kararları, Protocol'ü ve birleştirme kuralı.
│   │   ├── skills.py                   SKILL.md frontmatter şeması; Tamga anahtarları standart metadata altında.
│   │   ├── config.py                   tamga.yaml'ın Pydantic modeli.
│   │   └── config_loader.py            Config, paket, harici araç ve FTS5 denetimi (tek tam implementasyon).
│   ├── sources/
│   │   ├── __init__.py                 Kaynak katmanı açıklaması.
│   │   ├── c_source.py                 Vendor referans kodu (c_source): tanıma ve fail-closed register genişliği kuralı.
│   │   ├── registers/
│   │   │   ├── c_macros.py             #define/banner tarayıcı ve güvenli tamsayı ifade değerlendirici (C parser değil).
│   │   │   ├── adi_header.py           ADI REG_/BITP_/BITM_/ENUM_ header parser'ı (+ SPICMD_ komut kodları).
│   │   │   ├── cmsis_header.py         CMSIS _TypeDef/_BASE/_Pos/_Msk header parser'ı.
│   │   │   ├── svd.py                  cmsis-svd üzerine SVD parser'ı (derivedFrom, dim → alias, cluster).
│   │   │   ├── register_json.py        Şema doğrulamalı register_json parser'ı.
│   │   │   └── database.py             MergedRegisterDatabase: çok kaynak birleştirme + SOURCE_CONFLICT kaydı.
│   │   └── documents/
│   │       ├── pdf_backend.py          PdfBackend sözleşmesi ve (doğrulanmış) kütüphane karşılaştırması.
│   │       ├── pdfium_backend.py       pypdfium2 backend'i (birincil).
│   │       ├── pypdf_backend.py        pypdf backend'i (yedek).
│   │       ├── text.py                 Ligatür/özel karakter temizliği, bölünmüş identifier birleştirme, identifier çıkarma.
│   │       ├── pdf_identity.py         PDF türü, doküman kimliği, revizyon önerisi (kesinlik bilgisiyle).
│   │       └── pdf_parser.py           PDF DocumentParser: sayfa eşleme, bölüm, tablo/şekil, parça, tanım işareti.
│   ├── search/
│   │   ├── fts5.py                     FTS5 SearchProvider: metin/BM25, identifier anahtar tablosu, trigram.
│   │   ├── fts5_probe.py               Gerçek FTS5/trigram sanal tablo yoklaması (core'dan taşındı).
│   │   ├── query.py                    Sorguyu identifier adayları ve kelimelere ayırma (FTS5 sözdizimi geçirilmez).
│   │   └── revisions.py                supersedes ile en yeni revizyon çözümü ve belirsizlik tespiti.
│   ├── platform/                       Uygulama katmanı: paket iş akışları (core bunu import etmez).
│   │   ├── registries.py               Entry point'lerden parser/backend kayıt defterleri.
│   │   ├── recognize.py                Klasördeki dosyaları parser skorlarıyla tanıma.
│   │   ├── prompter.py                 init soruları: etkileşimli, betikli, etkileşimsiz (varsayım kaydı).
│   │   ├── build.py                    Paket yükleme, register DB kurma, doküman (yeniden) indeksleme.
│   │   ├── init.py                     platform init akışı.
│   │   ├── check.py                    platform check: conformance + kapsama raporu.
│   │   ├── reindex.py                  platform reindex.
│   │   ├── discovery.py                Paket keşfi: geçersiz paket loglanır ve atlanır.
│   │   ├── search_service.py           Paketler üzerinde arama (+ uyarılar, en yakın adaylar).
│   │   ├── manifest_io.py              platform.yaml yazımı (varsayımlar yorum başlığında).
│   │   ├── datasheet_registers.py      Datasheet register tablolarından cited reset ve erişim (tam tablo kuralı).
│   │   ├── widths.py                   Register genişliği önerisi: vendor kuralı + datasheet düzeni (corroborated/heuristic).
│   │   └── store.py                    .index/ düzeni ve JSON dosyaları.
│   ├── tools/
│   │   ├── __init__.py                 Araç katmanı açıklaması.
│   │   ├── models.py                   Dokuz aracın Pydantic giriş/çıkış modelleri.
│   │   ├── context.py                  Sunucu durumu: config, paketler, register DB önbelleği, başlangıç sorunları.
│   │   ├── output.py                   Boyut limiti, sayfalama, profil biçimlendirme, oturum kaydı (calls.jsonl).
│   │   ├── platform_tools.py           platform_info.
│   │   ├── register_tools.py           register_lookup (çatışma, FACT_MISSING, DEVICE_SPECIFIC, cited_only).
│   │   ├── codegen.py                  register_generate_header (memory_mapped / bus_port + port prototipleri).
│   │   ├── doc_tools.py                doc_search.
│   │   ├── compile.py                  compile_check (toolchain başına; bastırma tespiti).
│   │   ├── analyze.py                  static_analyze (cppcheck, clang-tidy, config kuralları).
│   │   └── server.py                   MCPServer kaydı ve dağıtım; sonraki faz araçları NOT_IMPLEMENTED.
│   ├── hooks/__init__.py               Hook implementasyonlarının yeri (Faz 4).
│   └── skills/__init__.py              Yerleşik skill'lerin ve Skill Manager'ın yeri (Faz 4/8).
└── tests/
    ├── __init__.py                     Test paketi işaretçisi.
    ├── factories.py                    Açıkça sahte provenance, cihaz, manifest, config ve araç fabrikaları.
    ├── test_config.py                  Config modeli ve yükleyici (alanlar, enum'lar, yollar, paketler, araçlar).
    ├── test_fts5_probe.py              tamga.search.fts5_probe: gerçek FTS5 testi ve FTS5'siz/trigram'sız sahte SQLite.
    ├── test_contract_changes.py        Onaylanan 7 sözleşme değişikliğinin doğrulayıcıları ve davranışı.
    ├── test_platform_manifest.py       platform.yaml şeması ve core_api_version uyumu.
    ├── test_device.py                  Device uyumluluk kuralları; adres/veri genişliği; boş kalan değerler.
    ├── test_provenance.py              Köken ayrımı, ayrı konum alanları, tek satır biçimleri.
    ├── test_registers.py               Register modeli ve register_json datasheet zorunluluğu.
    ├── test_documents.py               Deterministik chunk_id ve chunk provenance'ı.
    ├── test_envelope.py                Zarf kuralları ve her hata kodunun hint'i.
    ├── test_identifiers.py             Normalizasyon tablosundaki her kural (önekler sahte paketten).
    ├── test_lookup_policy.py           Olmayan register için yanlış pozitif yok; aday listesi ve sırası.
    ├── test_search_fusion.py           İki sahte sağlayıcıyla katman, RRF, tekilleştirme, partial.
    ├── test_hooks.py                   En kısıtlayıcı kazanır, onay düşüşü, hata politikası.
    ├── test_skills.py                  Skill frontmatter şeması.
    ├── test_registry.py                Plugin keşfi ve kayıt defteri ayrımı.
    ├── test_structured_log.py          JSON log ve çağrı kimliği ilişkilendirmesi.
    ├── test_tools.py                   Araç modelleri ve MCPServer kaydı.
    ├── test_cli.py                     CliRunner ile tüm iç içe komutlar ve çıkış kodları.
    ├── test_architecture.py            İmport yönü, sabitler modülü, dosya docstring'leri, core'da yeni FTS5 kodu yok.
    ├── pdf_synth.py / fake_package.py  Sentetik PDF üretici ve sahte paket kurucu (header + 2 revizyon datasheet + app note).
    ├── conftest.py                     Oturum başına bir kez kurulan sahte paket.
    ├── fixtures/                       Sahte ADI tarzı header, CMSIS tarzı header, SVD.
    ├── test_pdf_backends.py            İki backend'in gerçek PDF'le doğrulanması (TODO(verify) kapanışı).
    ├── test_document_text.py           Ligatür, bölünmüş identifier, identifier çıkarma.
    ├── test_pdf_identity.py            Tür/kimlik/revizyon tanıma ve kesinlik.
    ├── test_pdf_parser.py              Sayfa eşleme, bölüm, tablo, parça, tanım işareti, determinizm.
    ├── test_register_parsers.py        ADI/CMSIS header, SVD, register_json, makro değerlendirme.
    ├── test_register_database.py       Birleştirme, SOURCE_CONFLICT, yalnızca kimlik eşleşmesiyle lookup.
    ├── test_fts5_provider.py           Idempotent upsert, silmeler, filtreler, revizyon, degrade, sahte 2. sağlayıcı.
    ├── test_search_quality.py          13 arama kalite senaryosu, altın set (recall@5, MRR), isteğe bağlı gerçek AD5941.
    ├── test_platform_init.py           init: tanıma, sorular, varsayımlar, user_input provenance, cited öneriler.
    ├── test_conformance.py             Tüm paketlere parametrik conformance + 3 kasıtlı bozuk paket.
    ├── test_cli_platform.py            init/check/reindex/list/search uçtan uca (CliRunner).
    ├── test_device_applicability.py    Çok cihazlı dokümanda cihaza özgü içerik: tespit, check ve arama notları.
    ├── fixtures/c/                     Kasıtlı hatalı C dosyaları (sözdizimi, implicit conversion, malloc) ve bastırma dosyası.
    ├── fixtures/vendor/                Sentetik vendor sürücüsü (genişlik kuralı) ve deseni bozulmuş kopyası.
    ├── tool_project.py                 Sentetik SPI (register_json) ve MCU (SVD) paketli proje kurucu.
    ├── test_datasheet_registers.py     Datasheet tablo ayrıştırma, reset çelişkisi, cited salt-okunur; gerçek AD5941 sayıları.
    ├── test_width_rules.py             c_source çıkarıcısı (fail-closed), derivation method'ları, genişlik önerisi ve geri çekme.
    ├── test_tool_registers.py          register_lookup, register_generate_header; gerçek AD5941 header'ıyla birebir adres/maske.
    ├── test_tool_compile_analyze.py    compile_check (iki toolchain, bastırma, compile_commands) ve static_analyze.
    ├── test_tool_server.py             doc_search, platform_info, oturum kaydı, boyut limiti, stdio sunucu ve MCP istemcisi.
    └── test_demo.py                    Uçtan uca demo: araç çağrı sırası, iki toolchain, simülasyon portuyla host çalıştırma.
```

## 5. Kurulum ve çalıştırma

```bash
uv sync
```

```bash
uv run tamga check-config tamga.yaml
```

```bash
uv run ruff check . && uv run mypy --strict . && uv run pytest
```

Gereksinim: Python 3.11+, uv. Harici derleyiciler/analizörler yalnızca config'te
`required: true` ise zorunludur; örnek `tamga.yaml` yalnızca host `gcc`'yi zorunlu tutar.

### MCP sunucusu ve Claude Code'a ekleme

`tamga serve --config <proje>/tamga.yaml` MCP sunucusunu **stdio** üzerinden çalıştırır. stdout yalnızca MCP
kanalıdır; başlangıç uyarıları ve JSON loglar stderr'e gider. Config okunamaz/şema geçersizse çıkış 2'dir; eksik
toolchain, analizör veya paket sunucuyu durdurmaz: stderr'e yazılır, `platform_info` çıktısında (zarfın
`warnings`'inde, etkilenen araçlarla) görünür ve etkilenen araç kendi hatasını döner (`TOOLCHAIN_MISSING`,
`PACKAGE_NOT_FOUND`, …).

1. Depoyu kurun (`uv sync`) ve AD5941 paketinin depoda olmayan vendor dosyalarını yerleştirin
   (`platforms/ad5941/README.md`), sonra indeksi kurun:

```bash
uv run tamga platform reindex platforms/ad5941
```

2. Projenin config'ini doğrulayın (demo için `examples/ad5941_demo/tamga.yaml`):

```bash
uv run tamga check-config examples/ad5941_demo/tamga.yaml
```

   **Hangi config?** Depo kökündeki `tamga.yaml` yalnızca boş örnek paketi (`platforms/example_ic`) gösterir;
   AD5941 için her komutta `examples/ad5941_demo/tamga.yaml` verilir (`check-config`, `search --config`, `serve
   --config`, `platform list --config`). Config verilmeyen komutlar çalışma dizinindeki `tamga.yaml`'ı, yani örnek
   paketi kullanır.

3. Sunucuyu Claude Code'a ekleyin (yolları mutlak verin; `--scope project` projede `.mcp.json` yazar):

```bash
claude mcp add tamga --scope project -- uv --directory /abs/yol/Tamga run tamga serve --config /abs/yol/Tamga/examples/ad5941_demo/tamga.yaml
```

   Aynı kayıt elle `.mcp.json` olarak:

```json
{
  "mcpServers": {
    "tamga": {
      "command": "uv",
      "args": ["--directory", "/abs/yol/Tamga", "run", "tamga", "serve",
               "--config", "/abs/yol/Tamga/examples/ad5941_demo/tamga.yaml"]
    }
  }
}
```

4. Claude Code'da `/mcp` ile sunucunun bağlandığını ve dokuz aracın listelendiğini görün.

Her araç çağrısı `<config klasörü>/.tamga/sessions/<zaman>-<kimlik>/calls.jsonl` dosyasına bir satır yazar
(araç, argümanlar, durum, uyarı kodları, tüm provenance'lar tek satır biçiminde); yer `TAMGA_SESSION_DIR` ile
değiştirilebilir. Faz 4 hook'ları bu dosyayı okuyacak.

## 6. CLI komutları ve örnekler

| Komut | Argümanlar | Başarı | Hata | Faz 1 durumu |
|---|---|---|---|---|
| `tamga check-config` | `<config.yaml>` | 0 | 2: geçersiz config, 3: eksik harici araç | **mevcut** |
| `tamga platform init` | `<klasör> [--non-interactive] [--device ID] [--device-name AD] [--kind mcu\|peripheral_ic] [--access-model memory_mapped\|spi\|i2c]` | 0 | 2: geçersiz girdi, 4: tanınamayan zorunlu bilgi | **mevcut** |
| `tamga platform check` | `<klasör>` | 0 | 5: conformance hatası | **mevcut** |
| `tamga platform reindex` | `<klasör> [--force]` | 0 | 6: indeksleme hatası | **mevcut** |
| `tamga platform list` | `[--config <yaml>] [--platforms-dir <klasör>]...` | 0 | — | **mevcut**; geçersiz paketler hata koduyla "skipped" |
| `tamga search` | `<sorgu> [--package] [--device] [--doc-type] [--doc-id] [--revision] [--section] [--source] [--limit] [--config] [--platforms-dir]... [--json]` | 0 | 7: arama motoru kullanılamıyor | **mevcut** |
| `tamga serve` | `--config <yaml>` | 0 | 2: config okunamaz / şema geçersiz | **mevcut**; eksik araç/paket sunucuyu durdurmaz (stderr + `platform_info`) |

Tüm çıkışlar `tamga.core.exit_codes.ExitCode` üzerinden yapılır. Tire'li tek kelime komutlar
(`platform-init` vb.) yoktur.

`--device/--device-name/--kind/--access-model` (Faz 2'de eklenen, geriye uyumlu seçenekler):
dokümanlardan çıkarılamayan zorunlu bilgileri `--non-interactive` modda vermenin yoludur; değerler
`user_input` provenance'ıyla (`context: "platform init: --kind"`) kaydedilir. `search` paketleri
şuradan bulur: `--platforms-dir` ve/veya `--config`; ikisi de yoksa çalışma dizinindeki `tamga.yaml`,
o da yoksa `./platforms`.

Örnek (`tamga search REG_AFE_AFECON` benzeri bir sorgu, sahte paket):

```
1. [normalized_identifier/prefix_stripped] [FAKE-DS-0042 datasheet Rev. B, s. 7, Bölüm 6.2, Tablo 11]
   6.2 Register Details Fake AFE Configuration Register Address 0x00002000, Reset: 0x00080000, Name: FKAFECON ...
```

**`9: NOT_IMPLEMENTED`** — sözleşmede tanımlı olup fazı henüz gelmemiş komutların ortak çıkış
kodudur (Faz 3 itibarıyla hiçbir komut iskelet değildir). Tablodaki hata kodları (2–7) yalnızca **gerçek
hatalarda** kullanılır. `serve` yalnızca config okunamaz veya şema geçersizse 2 ile çıkar; `required: true` olan
bir toolchain'in eksikliği `check-config`'te hata (3) olmaya devam eder, ama `serve`'ü durdurmaz.

Örnek çıktı (`uv run tamga check-config tamga.yaml`):

```
warning: TOOLCHAIN_MISSING [toolchains.1]: toolchain target: executable 'arm-none-eabi-gcc' not found (hint: ...)
package example_ic 0.1.0: device EXAMPLE-IC
tool toolchain host: ok (/usr/bin/gcc, version 13.3.0)
search provider fts5: available
config OK
```

`platform init` adımları (ayrıntı: `src/tamga/platform/init.py`):

1. Klasör özyinelemeli taranır; her dosya **içeriğine** bakan `can_parse` skorlarıyla tanınır
   (uzantıya güvenilmez). Tanınamayan dosyalar raporlanır, kaynak sayılmaz.
2. Düşük skorlu (< 0.8) tanıma ve belirsiz PDF türü/kimliği/revizyonu tek tek sorulur;
   `--non-interactive`'de öneri **varsayım** olarak kaydedilir, raporlanır ve `platform.yaml`'ın
   yorum başlığına yazılır. Tanıma yöntemi `sources[].recognition` / `recognition_score`'da durur.
3. Aynı dokümanın birden çok revizyonu: revizyon sırasından (`0 < 1 < … < A < B`) en yeni önerilir,
   kullanıcı onaylar; sonuç açık `supersedes` listesidir ve kararın kendisi
   `supersedes_provenance` (`user_input`, soru + yanıt) olarak saklanır. Etkileşimsiz modda karar
   varsayımdır, provenance'ı yoktur.
4. Cihaz kimliği, `kind`, `access_model` (ve isteğe bağlı cihaz adı, `Sourced[str]`) dokümandan
   çıkarılmaz: seçenekten veya sorudan gelir, `user_input` provenance'ıyla (`user_asserted`) kaydedilir. Yoksa (`--non-interactive`) çıkış 4,
   hiçbir dosya yazılmaz.
   **Var olan `platform.yaml`'daki onaylar sessizce yeniden kullanılmaz:** init önce hepsini (cihaz bilgileri,
   revizyon kararları, kullanıcının bildirdiği kaynak türleri, `decisions` kayıtları, önekler, onaylı bus/adres
   bilgileri; kayıtlıysa tarihleriyle) listeler ve "bu onayları koruyayım mı?" diye sorar. "no" → sıfırdan
   init (yalnızca dış kaynakların yol + sha256 kayıtları kalır). `--non-interactive`'de soru sorulamaz: onaylar
   korunur, liste uyarı ve varsayım olarak raporlanır.
   **Eksik kaynak:** önceki `platform.yaml`'daki bir kaynak artık diskte yoksa veya içeriği değiştiyse (sha256),
   ona dayanan hiçbir bilgi taşınmaz (bloklar, komut kodları, önekler, genişlikler, onay kayıtları); kaydı
   (yol + sha256) kalır, düşürülenler sayıyla raporlanır.
5. Header'dan gelen bloklar ve SPI komut kodları (`SPICMD_*`) cihaza `exact` olarak girer. Header'ın
   ad önekleri (`REG_<BLOK>_`, `RegisterParseResult.prefix_candidates`) yalnızca **önerilir** (kaynak
   satırlarıyla); kullanıcı onaylarsa `vendor_prefixes`'e yazılır. Onaysız önek normalizasyona girmez;
   etkileşimsiz modda öneri raporlanır ve `platform.yaml` yorumuna yazılır.
6. Dokümanlar indekslenir. SPI cihazı için `spi_mode` ve `max_clock_hz` doküman aramasıyla
   **önerilir** (sayfa atfıyla, `cited`); yalnızca kullanıcı onaylarsa yazılır. Etkileşimsiz modda
   öneri raporlanır, alan boş kalır. Hiçbir değer ezberden doldurulmaz.
7. `.index/coverage.json` ve `.index/init_report.json` yazılır.

**Onay kayıtları (`decisions`).** Kullanıcının her onayı (önekler, bus/adres bilgisi, register genişlikleri)
`platform.yaml`'da **bir kez** `DecisionRecord` olarak durur: `id`, soru, yanıt, tarih (`given_at`), neye uygulandığı
(`applies_to`), ortak kural ve ortak dayanaklar (`shared_bases`, ör. `ad5940.c:852/860/949/974`). Onayladığı her
bilgi kendi dayanaklarına ek olarak `{origin: decision, decision_id: …}` referansı taşır. `PlatformManifest.resolve`
referansı çözerek tam provenance'ı (kullanıcı onayı + ortak dayanaklar) üretir; araçlar her zaman çözülmüş halini
gösterir. Doğrulayıcı bilinmeyen referansı ve çözüldüğünde iki farklı dosya + onay şartını sağlamayan
`corroborated` türetmeyi reddeder. Yükleme anında, dayandığı bir dosya eksik veya değişmiş olan genişlik
kullanılmaz (`tamga.platform.build.width_status`).

`check-config` sırası: YAML → `ProjectConfig` doğrulaması → yolların varlığı → paketlerin
yüklenmesi, cihaz/board seçimi ve `core_api_version` uyumu → toolchain ve etkin analizörlerin
varlığı ve sürüm aralığı → arama sağlayıcılarının sağlığı. Core hiçbir arama motorunu doğrudan
çağırmaz ve hiçbir sağlayıcıyı adıyla tanımaz: `search.providers` serbest kimlik listesidir ve
`tamga.search_providers` entry point grubunda kayıtlı sağlayıcılara göre doğrulanır (kayıtlı olmayan
kimlik → `CONFIG_INVALID`, çıkış 2). Anahtar yoksa keşfedilen tüm sağlayıcılar kullanılır (hiç yoksa
`CAPABILITY_MISSING`, çıkış 3). Seçilen her sağlayıcının `health()` sonucu kullanılır (kullanılamıyor
→ hata 3, `health().warnings` → uyarı). Yeni bir sağlayıcı eklemek Core değişikliği gerektirmez. FTS5 sağlayıcısının sağlığı, SQLite sürümüne bakılarak değil, bellekte
gerçek bir FTS5 sanal tablosu oluşturulup sorgulanarak belirlenir (`tamga.search.fts5_probe`);
trigram tokenizer yoksa `warnings`'e girer. Config hatası araç hatasından önceliklidir (2 > 3).

## 7. Device, platform paketi ve proje farkı

| Kavram | Kapsam | Nerede |
|---|---|---|
| **Device** (`DeviceDefinition`) | Tek bir cihazın gerçekleri: tür, erişim modeli, adresleme, bus protokolü, bloklar | `platform.yaml` → `devices` |
| **Board** (`BoardDefinition`) | Cihaza **kimlikle** referans veren kart: clock kaynağı, pin atamaları | `platform.yaml` → `boards` |
| **Platform paketi** | Cihaz başına, tekrar kullanılabilir: dokümanlar, header'lar, SVD, skill'ler, manifest, indeks | `platforms/<paket>/` |
| **Proje** | İş başına: seçilen paketler (ör. bir MCU + bir harici entegre), derleyiciler, build, codegen, kurallar | `tamga.yaml` |

`DeviceDefinition` alanları:

| Alan | Görevi |
|---|---|
| `kind` | `mcu` \| `peripheral_ic` |
| `access_model` | `memory_mapped` \| `spi` \| `i2c` |
| `register_addressing` | Register **adres** genişliği ve **veri** genişliği (ayrı alanlar; veri için varsayılan + register başına istisna), adres adımı, otomatik adres artırma |
| `bus_protocol` | Yalnızca spi/i2c: faz sırası ve genişlikleri, komut kodları, SPI modu, maks saat, I2C adresi |
| `endianness` | Yalnızca anlamlıysa (çok baytlı aktarım / MCU bellek düzeni); tüm register'lar 8 bit ise reddedilir |
| `core` / `memory_regions` | Yalnızca `mcu` |
| `blocks` | Çevrebirimler / iç bloklar |

Her değer `Sourced[T]` (değer + provenance) olarak tutulur; kaynakta olmayan değer **boş kalır**,
varsayılanla doldurulmaz. Doğrulayıcı uyumsuz kombinasyonları reddeder (`peripheral_ic` +
`memory_regions`, `mcu` + `spi`, memory_mapped + `bus_protocol`, i2c + `spi_mode` ...).

`platform.yaml`: `package` (id, sürüm, `core_api_version` aralığı, vendor önekleri, yer tutucu
harfler), `devices`, `boards`, `sources` (yol, sha256, tür, doküman kimliği, revizyon, alt biçim,
tanıma yöntemi, `in_repo`, `supersedes`), `coverage` (exact / cited_only / none sayıları). Vendor
dosyaları repoya konmayabilir; yol + hash yeterlidir.

Vendor önekleri (`vendor_prefixes`) ve yer tutucu harfler (`placeholder_tokens`) **yalnızca
paketten** gelir; Core'da hiçbir isimlendirme geleneği yazılı değildir (varsayılanları boştur).
`PackageInfo.identifier_rules()` bunları eşleştirmeye `IdentifierRules` olarak verir.

**En yeni revizyon** açık `supersedes` alanıyla belirlenir; revizyon dizgisinden tahmin edilmez.
Bir kaynak, aynı `doc_id`'nin yerini aldığı revizyonlarını listeler:

```yaml
sources:
  - {path: docs/fake_ds_revA.pdf, kind: pdf_datasheet, doc_id: FAKE-DS, revision: A, ...}
  - {path: docs/fake_ds_revB.pdf, kind: pdf_datasheet, doc_id: FAKE-DS, revision: B, supersedes: [A], ...}
```

Şema şunları reddeder: kendi revizyonunu listeleme, `doc_id`/`revision` olmadan `supersedes`,
aynı revizyonun iki kez geçmesi, döngü ve birden çok revizyonu olup en yenisi belirsiz kalan
doküman. Arama filtresinde çözümü mevcut (`tamga.search.revisions`): revizyon filtresi yoksa
yerini yeni revizyona bırakmış revizyonlar gizlenir.

`tamga.yaml` bölümleri: `profile`, `package_paths`, `packages`, `toolchains` (toolchain başına
`version_policy: warn | block`, varsayılan `warn`), `build`
(compile_commands **veya** include + define), `codegen` (işlem seviyesinde port API: bir register
okuma/yazma = tek port çağrısı, bölünmez işlem; çağrı içindeki CS çevrimi sayısı cihaza özgüdür ve port
belgesinde kaynaklı yazılır — AD5941'de iki: SETADDR, sonra READREG/WRITEREG, s. 104; port durum kodu döner),
`analysis`, `rules`,
`hooks` (critical hata = BLOCK sabit; informational: continue | warn | block), `citation`
(strict | warn), `search`, `limits`.

`version_policy`: `warn` → `check-config` uyarı verir, `compile_check` derleyip `partial` döner;
`block` → `check-config` hata verir (çıkış 3), derlemeyi engellemek Faz 4'teki kritik
`before_compile` hook'unun işidir (Faz 1'de yalnızca şema alanı vardır).

## 8. Provenance ve sonuç zarfı

`Provenance`, `origin` alanıyla ayrılan dört modelin birleşimidir; kökenler asla karışmaz:

| origin | İçerik | Tek satır örneği |
|---|---|---|
| `document` | kaynak türü, dosya, hash, doküman kimliği, revizyon, **PDF sayfa aralığı**, **basılı sayfa aralığı**, **dosya:satır** (üçü ayrı alan), bölüm, tablo/şekil, SVD yolu | `[fake_ic.h:1234]`, `[FAKE-IC datasheet Rev. Z, s. 56–58, Tablo 30]` |
| `user_input` | hangi komutta/soruda, ne zaman | `[kullanıcı girdisi: platform init]` |
| `derived` | türetme kuralı + dayandığı provenance'lar (boş olamaz) + `method` | `[türetilmiş: fake_ic.h:1234 + fake_ic.h:1240]` |
| `tool_run` | araç adı, sürümü, tam komut satırı | `[araç: gcc 13.3.0: gcc -fsyntax-only drv.c]` |

(Örneklerdeki numaralar biçim göstermek içindir.) PDF kaynağında `dosya:satır`, header kaynağında
sayfa alanları doğrulayıcı tarafından reddedilir.

`DerivedProvenance.method` türetmenin güvenini belirler:

| method | `confidence_of` | Tek satır | Koşul |
|---|---|---|---|
| `computed` (varsayılan) | dayanakların en zayıfı | `[türetilmiş: …]` | — |
| `heuristic` | `heuristic` | `[heuristic türetme: …]` | kaynağın açıkça yazmadığı bir düzenden çıkarım |
| `corroborated` | `exact` | `[doğrulanmış türetme: kaynak1 + kaynak2]` | en az iki **farklı dosyadan** document kökenli dayanak, bir `user_input` onayı, `conflicts` boş |

`register_generate_header` heuristic dayanaklı her sabitin yorumuna `heuristic` yazar; Faz 4 kaynak denetim
hook'u alanı okur. Kaynak türleri arasında `c_source` (vendor referans kodu, ör. sürücü `.c`) vardır: register
üretmez, aranmaz; yalnızca fail-closed genişlik kuralı okunur (`tamga.sources.c_source`).

**Sonuç zarfı** (`ResultEnvelope[T]`): `status` (ok | partial | error), `confidence`, `profile`,
`items`, `truncated`, `next_cursor`, `warnings`, `provenance`, `error`. `T` mutlaka
`ProvenancedItem` alt sınıfıdır, yani her öğe kendi provenance'ını taşır; provenance'sız öğe
doğrulamadan geçmez. Başarılı zarf zarf düzeyinde provenance ister; `partial` bir uyarı ister;
`error` bir `ToolError` (kod + mesaj + **hint**) ister.

Yalnızca uyarı olan kodlar (`WarningCode`): `DEVICE_SPECIFIC` (içerik başka bir cihaza özgü) ve `FACT_MISSING`
(çıktının gerektirdiği bir bilgi hiçbir kaynakta yok; değer uydurulmadı, o kısım üretilmedi).

Hata kodları: `SOURCE_NOT_FOUND`, `REGISTER_NOT_FOUND`, `SOURCE_CONFLICT`, `PACKAGE_INVALID`,
`PACKAGE_INCOMPATIBLE`, `TOOLCHAIN_MISSING`, `SEARCH_UNAVAILABLE`, `PROVIDER_FAILED`, `TIMEOUT`,
`OUTPUT_TOO_LARGE`, `HOOK_BLOCKED` ve diğerleri (`tamga.core.errors.ErrorCode`); her kodun
ajana ne yapacağını söyleyen varsayılan bir hint'i vardır.

**Loglama:** satır başına bir JSON nesnesi; `tool_call`, `error`, `hook_decision`,
`source_access` (hangi dosya/sayfa okundu), `config_check` olayları; hepsi `call_scope()` ile
verilen çağrı kimliğini taşır.

## 9. RegisterSourceParser, DocumentParser, RegisterDatabase, DocumentIndex ve SearchProvider

| Sözleşme | Görev | Durum |
|---|---|---|
| `RegisterSourceParser` | `can_parse(path) -> skor`, `parse(path, context) -> RegisterParseResult` (register'lar + tanınamayan içerik raporu) | mevcut: `c_header.adi_bitp_bitm`, `c_header.cmsis`, `svd`, `register_json` |
| `DocumentParser` | `can_parse(path) -> skor`, `parse(path, identifiers, context) -> DocumentParseResult` (chunk'lar + sayfa eşleme raporu) | mevcut: `pdf` |
| `PdfBackend` | sayfa metni, metadata, outline, PDF sayfa etiketleri | mevcut: `pypdfium2` (birincil), `pypdf` |
| `RegisterDatabase` | birden çok kaynağı birleştirir; farklılıkta `RegisterConflict` üretir, sessizce seçmez | mevcut: `MergedRegisterDatabase` |
| `DocumentIndex` | Core/araç/ajanın gördüğü tek arama arayüzü | `FederatedDocumentIndex` mevcut |
| `SearchProvider` | `provider_id`, `capabilities()`, idempotent `upsert`, `delete_document`, `delete_by_source_hash`, `search`, `health` | mevcut: `Fts5SearchProvider` |
| `RegisterParseResult` register dışı alanları | tipli `blocks` (`DeviceBlock`), `command_codes` (`CommandCode`), `aliases` (`IdentifierAlias`), `prefix_candidates` (`PrefixCandidate`); her öğe kaynağa dayanan provenance taşımak zorunda (doğrulayıcı `user_input`/`tool_run` kökenli öğeyi reddeder). Önek adayları yalnızca öneridir | mevcut |
| `ParseContext.source_kind` | `platform.yaml`'daki tür; doküman parser'ı türü yalnızca bu boşsa kendisi tahmin eder | mevcut |
| `ProviderHealth.warnings` | kullanılabilir ama kısıtlı sağlayıcının uyarıları (ör. trigram yok); `check-config` bunları uyarı olarak gösterir | mevcut |

**Kaynak parser'ları** (`tamga.sources.registers`):

| Parser | Tanıdığı desenler | Provenance |
|---|---|---|
| `c_header.adi_bitp_bitm` | banner = blok; `REG_<BLOK>_<REG>` adres; `REG_<BLOK>_<REG>_RESET`/`RSTVAL_` reset; `BITP_`/`BITM_` (ve `_ADI_MSK_3(...)`) alan; `ENUM_` + yorumdaki `ALAN:` sayısal değer; `SPICMD_` komut kodu. Desenler gerçek ad5940lib header'ı incelenerek belirlendi (TODO(verify): tek vendor header'ına dayanıyor). Register genişliği header'da yok → boş, kapsama raporunda listelenir | `dosya:satır`; alan BITP+BITM(+ENUM) satırlarından `derived` |
| `c_header.cmsis` | `typedef struct {...} X_TypeDef` (üye sırası + tip boyu → offset, dizi, `RESERVED`), `X_BASE` ifadeleri, `((X_TypeDef *) X_BASE)` örnekleri, `_Pos`/`_Msk` | üye satırı; adres taban+offset'ten `derived` |
| `svd` | cmsis-svd 0.6: derivedFrom çözülmüş, dim açılmış (her öğe için `X[i]` = `Xi` alias'ı), cluster, access, modifiedWriteValues, readAction | SVD yolu `çevrebirim/register[/alan]` |
| `register_json` | `RegisterJsonDocument` şeması (datasheet atfı zorunlu) | `dosya:satır` + doc_id/revizyon/bölüm/tablo |

Hiçbiri tam C/XML anlamlandırıcısı değildir; tanınamayan her yapı `UnrecognizedContent` olarak
satırıyla raporlanır (`platform check` → `.index/coverage.json`). SPI/I2C cihazlarında header'dan
gelen `absolute` adresler `device_register` olarak etiketlenir (ADI lehçesi MCU'larda da kullanılır).

**Cihaza özgü içerik** (`tamga.sources.documents.applicability`, `tamga.platform.device_notes`):
`doc_id` birden çok cihaz adlandırıyorsa (`AD5940/AD5941`), parçalardaki kısıtlayıcı ifadeler
bulunur: açık (`X (AD5940 only)`, `available on AD5940 only`) ve sezgisel (tek bir cihazı özne
alan cümle: `The AD5941 has three GPIO pins`). Paketin cihazı dışındaki cihaz için olanlar
aramada sonucun `device_notes` alanında ve zarfın `warnings`'inde `DEVICE_SPECIFIC` uyarı kodu
(`status` ok kalır; CLI'da sonucun altında), `platform check`'te uyarı ve
`coverage.json` → `device_specific` olarak (parçanın tanımladığı register'larla) görünür. Gerçek
datasheet'te 10 ifade bulunur; `ADCCON` (`AIN6`, s. 62–63) ve `CLKCON0` (`GPIO5`, s. 132)
AD5940'a özgü değerler içerdikleri için işaretlenir. Pin tablosundaki cihaz sütunları (s. 19–21)
henüz okunmaz.

**FTS5 sağlayıcısı** (`tamga.search.fts5`): paket başına `.index/search.sqlite`; tablolar: `chunks`
(meta + metin), `chunk_text` (FTS5 unicode61, BM25), `idents` (orijinal yazım, normalize anahtar,
önek atılmış anahtar, yer tutucu bayrağı, geçiş sayısı, *tanım* bayrağı; alt çizgi bölünmez) ve
`ident_tri` (trigram; SQLite desteklemiyorsa kısmi katman kapanır ve `CAPABILITY_MISSING` uyarısı
verilir). Sorgu akışı: identifier adayları önce exact → normalized → partial katmanlarında aranır
(her aday Core'un `match_identifier`'ı ile sınıflanır), kalan kelimeler BM25 ile; kullanıcı sorgusu
FTS5 sözdizimine geçmez (kelimeler tek tek tırnaklanır). Alt çizgi/nokta içeren veya harf+rakam
karışık "güçlü" identifier'lar **yalnızca** identifier katmanlarında aranır (olmayan bir ad için
BM25 yakın-tutarsızlığı dönmez). Sağlayıcı kuralı: sorgunun yalnızca vendor önekine düşen ters
kısmi eşleşme (`REG_BLK_X` ↔ `BLK`) sayılmaz. Tanım önceliği sağlayıcıda değil füzyonda uygulanır
(`ranking_notes=[definition_priority]`, `heuristic`). Revizyon filtresi yoksa `supersedes` ile
yerini yeni revizyona bırakmış revizyonlar gizlenir; bağı olmayan birden çok revizyon varsa hepsi
döner ve zarfa `SOURCE_CONFLICT` uyarısı eklenir. Birden çok paket aranırken paket başına bir
sağlayıcı (`fts5:<paket>`) çalışır, sonuçlar RRF ile birleşir. Sonuç yoksa ve sorgu identifier
içeriyorsa "en yakın adaylar" (önce Core'un kısmi eşleşmeleri, sonra benzer yazımlar) **sonuç
olarak değil**, öneri olarak döner.

Parser'lar `tamga.register_parsers` / `tamga.document_parsers` entry point gruplarından veya
modül düzeyinde `TAMGA_PLUGINS` listesi içeren bir dizinin taranmasıyla, **ayrı** kayıt
defterlerinden keşfedilir. Register kayıt defteri yalnızca yapısal türleri, doküman kayıt
defteri yalnızca `pdf_*` türlerini kabul eder.

**Birleştirme kuralları** (`tamga.core.search_fusion`, mevcut):

1. Önce `match_tier`: `exact_identifier > normalized_identifier > partial_identifier > lexical`
   (`semantic` ileride `lexical` ile aynı katmanda). Katman içinde `match_kind` alt grupları
   sıralar: `partial_forward > partial_reverse > index_unverified`; bu bir skor değil, kategoridir.
2. Farklı sağlayıcıların skorları karşılaştırılmaz; aynı katmanda birden çok sağlayıcı varsa
   Reciprocal Rank Fusion (k = 60), tek sağlayıcıda kendi sırası.
3. Aynı chunk tek sonuç olur; en yüksek katman korunur, bulan sağlayıcılar `found_by`'da listelenir.
4. Kaynak güven seviyesi sıralamayı etkilemez; `source_confidence` olarak gösterilir ve filtrelenebilir.
5. Bir sağlayıcı düşerse `status=partial` + uyarı; hiçbiri çalışmazsa `SEARCH_UNAVAILABLE`.
6. Identifier'ı **tanımlayan** chunk'ın öne alınması `ranking_notes=[definition_priority]`,
   `ranking_confidence=heuristic` ile işaretlenir.
7. `index_unverified` türündeki sonuç "index mapping not verified" uyarısını taşır; zarfa
   `INDEX_MAPPING_UNVERIFIED` uyarısı eklenir (durum `ok` kalır, çünkü veri eksik değildir).

Filtreler: paket, cihaz, doküman türü, doküman kimliği, revizyon, bölüm, kaynak dosya, kaynak
güveni. Revizyon filtresi yoksa her dokümanın en yeni revizyonu.

**Normalizasyon kuralları** (`tamga.core.identifiers`, mevcut, her biri test edilir):

| # | Kural | Örnek | Sonuç |
|---|---|---|---|
| 1 | Ayırıcılar (`_ . -> ::` boşluk) birleşir, büyük harfe çevrilir | `GPIOA_MODER`, `GPIOA.MODER`, `gpioa->MODER`, `gpioa_moder` | aynı anahtar `GPIOA_MODER`; birebir aynı metin değilse katman `normalized` |
| 2 | **Paketin `platform.yaml`'da beyan ettiği** vendor önekleri atılır | paket `VNDR_` beyan ediyorsa: `VNDR_CTRL0` ~ `CTRL0` | `normalized`, asla `exact`; Core'da önek listesi yok, kural yoksa hiçbir şey atılmaz |
| 3 | Dizi/örnek indeksleri asla atılmaz | `ECAP1` vs `ECAP` | eşleşme yok |
| 4 | Yer tutuculu adlar desen olarak eşlenir (harfleri paket beyan eder) | paket `x` beyan ediyorsa: `GPIOx_MODER` ~ `GPIOA_MODER` | `normalized` (desen) |
| 5 | Sorgu, adayın ardışık token dizisi | `MODER` ~ `GPIOA_MODER` | `partial` / `partial_forward` |
| 6 | Aday, sorgunun ardışık token dizisine **birebir** eşit (yalnızca token sınırları; sorgu `_ . -> ::` ve boşlukla bölünür) | `CR1` ~ `TIM2_CR1`; `CR`, `SR`, `SCR1`, `IM2_CR1` ≁ `TIM2_CR1` | `partial` / `partial_reverse`, 5'in altında sıralanır |
| 7 | Köşeli parantezli indeks numaralı adla kendiliğinden eşdeğer **değildir** (indeks tabanı kaynağa göre değişir) | `ECAP[1]` ~ `ECAP1` / `ECAP0` / `ECAP2` / `ECAP_1` | en fazla `partial` / `index_unverified` + "index mapping not verified" uyarısı |
| 8 | Eşdeğerliği **kaynak açıkça tanımlıyorsa** (ör. SVD `dim`/`dimIndex` genişletmesi) alias olarak kaydedilir | SVD `ECAP[1]` = `ECAP1` tanımlıyor | `normalized` / `alias`, alias'ın provenance'ıyla |

**Register lookup kuralı** (`tamga.core.lookup_policy`, mevcut): bir register sorgusu asla
*başka* bir register'la yanıtlanmaz. Sonuç olarak yalnızca kimlik eşleşmeleri döner (`exact`,
`normalized`, `prefix_stripped`, `pattern`, `alias`). Kısmi eşleşmeler (`partial_forward`,
`partial_reverse`, `index_unverified`) hiçbir zaman sonuç değildir; kimlik eşleşmesi yoksa
yalnızca `REGISTER_NOT_FOUND` hatasının `details.closest_candidates` listesinde, türüyle ve
`forward > reverse > index_unverified` sırasıyla (en fazla 5) yer alır. Doküman aramasında
(`doc_search`) kısmi eşleşmeler sıralı sonuç olarak dönmeye devam eder; orada sonuç bir
register değil, alıntılanacak bir doküman parçasıdır.

Eşleşme sonucu (`IdentifierMatch`) katmanı ve türü (`MatchKind`) ayrı taşır. Kural 7, aynı
numarayı ve komşularını (0- ve 1-tabanlı numaralama) kabul eder; daha uzak numaralar eşleşmez.
Alias'lar (`IdentifierAlias`) yalnızca belge kökenli provenance ile kabul edilir (kullanıcı
beyanı veya araç çıktısı alias tanımlayamaz) ve register tarafından `RegisterDatabase.aliases()`
/ `IdentifierVocabulary.aliases` ile sunulur.

## 10. Tool, Hook ve Skill sözleşmeleri

**Araçlar** (`tamga.tools`; Faz 3'te altısı mevcut, `memory_profile`, `protocol_decode`, `model_footprint`
`NOT_IMPLEMENTED` hata zarfı döner): `platform_info`, `register_lookup`, `register_generate_header`,
`doc_search`, `compile_check`, `static_analyze`, `memory_profile`, `protocol_decode`, `model_footprint`.
Her araç `ResultEnvelope` döner; MCP sonucu aynı JSON'u metin ve `structuredContent` olarak taşır, hata
zarfında `isError` işaretlidir (kod ve hint yine içindedir).

| Araç | Davranış |
|---|---|
| `platform_info` | Proje config'indeki paket/cihaz başına: kind, access_model, bloklar, kaynak sayısı, kapsama özeti, `bus_protocol` (her değer kaynaklı), `missing_facts` (kaynakta olmayan bus/adres/genişlik bilgileri). Başlangıç sorunları (eksik toolchain/analizör/paket) zarfın `warnings`'inde etkilenen araçlarla; zarf `partial`. |
| `register_lookup` | Yalnızca kimlik eşleşmeleri sonuçtur (§9). Öğe: tanım (adres, genişlik, erişim, reset, alanlar — her biri provenance'lı), cihazın `access_model`'i ve erişimde kullanılan `data_width` (register'ın kendi genişliği veya cihazın `register_addressing`'i, kendi provenance'ıyla). Genişlik yoksa `data_width: null` + `FACT_MISSING`; kaynak çatışmasında (datasheet detay satırındaki reset değeriyle fark dahil) iki değer de `conflicts`'te + `SOURCE_CONFLICT`; tanımlayan doküman parçası register'ı/alanını başka cihaza kısıtlıyorsa `DEVICE_SPECIFIC` (status ok). Bulunamazsa `REGISTER_NOT_FOUND` + farklı register adayları + `doc_search` hint'i; yalnızca dokümanda tanımlıysa (`cited_only`) exact değer verilmez, hint tanım sayfasını gösterir. |
| `register_generate_header` | `memory_mapped`: `<stdint.h>`, `volatile` makrolar, `(1UL << n)` maskeler. `bus_port` (spi/i2c): config'teki port API'yi çağıran `static inline` fonksiyonlar (bir erişim = bir port çağrısı, durum kodu kontrol edilip yukarı taşınır) ve alan başına oku-değiştir-yaz yardımcıları; port API üretilmez, prototipleri `<ad>_port.h`'de. Herhangi bir kaynağın (datasheet tablosu dahil, `cited`) salt-okunur dediği alan/register'a yazma yardımcısı yok; reset değeri kaynaklar arasında farklıysa reset sabiti yok, iki değer kaynaklarıyla yorumda; W1C alan `w1c_` (yalnızca kendi maskesini yazar), read-to-clear `rc_` önekli ve yorumlu; genişliği bilinmeyen register'a yalnızca sabitler + `FACT_MISSING`; çatışmalı register'a hiçbir şey + `SOURCE_CONFLICT`; erişimi kaynakta olmayan register'ların yazma fonksiyonları yorumla işaretlenir + `FACT_MISSING`. Her sabitin üstünde provenance yorumu (`/* [ad5940.h:176–177] */`). |
| `doc_search` | Faz 2 indeksi üzerinde; sonuçlar `cited`, eşleşme katmanı ayrı alan, provenance doküman kimliği/revizyon/PDF ve basılı sayfa/bölüm/tablo/şekil. Filtreler CLI ile aynı. Metin `compact` ≈200, `standard` ≈600 karakter, `full` tam; `text_truncated` kısaltmayı söyler, sayfa bilgisi değişmez. Sayfalama `limit` + `cursor` (`next_cursor`). Cihaza özgü içerik `DEVICE_SPECIFIC` uyarısı. |
| `compile_check` | Config'teki her toolchain için ayrı derleme (geçici dizin, `-fsyntax-only`/`-c`, link yok); `compile_commands.json` girdisi varsa onun argümanları, yoksa include/define/standart. GCC ailesi `-fdiagnostics-format=json`, diğerleri clang biçimi metin. Bellekteki header'lar diskteki aynı adlı dosyalardan önce gelir. Bulgular dosya/satır/sütun/seviye/kural/mesaj; bastırmalar (`#pragma … diagnostic ignored`, `#pragma diag_suppress`, `cppcheck-suppress`, `NOLINT`, `-w`, `-Wno-…`) flag'i `suppression` olan uyarı bulgusu. Provenance tam komut satırı + gerçek sürüm. Timeout / çıktı limiti / derleyici yok → `TIMEOUT` / `OUTPUT_TOO_LARGE` / `TOOLCHAIN_MISSING`. |
| `static_analyze` | cppcheck (`misra*` kural seti → `--addon=misra`; kural metni olmadan çalıştığı için `CAPABILITY_MISSING` uyarısı), clang-tidy (`--checks=-*,<kural setleri>`) ve config `rules`'ının deterministik kontrolleri (`forbid_dynamic_alloc`, `forbid_recursion` — yalnız doğrudan özyineleme, `max_function_lines`). Satır içi bastırmalar bulgu; gerekçesiz bastırma `require_justification` ile bulgu. |

- Toolchain sürümü config'teki aralığın dışındaysa derleme **yine yapılır**: zarf `partial`,
  `TOOLCHAIN_VERSION_MISMATCH` uyarısı, gerçek sürüm `tool_run` provenance'ında.
- `static_analyze` "kural kontrolü bulguları" döner; MISRA uygunluk sertifikası iddia etmez.
- Çıktı boyutu `limits.max_output_bytes` ile sınırlıdır: sığmayan öğeler kesilir (`truncated`,
  `OUTPUT_TOO_LARGE` uyarısı; `doc_search`'te `next_cursor`), tek öğe bile sığmazsa hata. Örn. AD5941'in
  `platform_info` `full` çıktısı 203 genişlik provenance'ıyla demo limitini aşar; `standard` kullanılır.
- Profil davranışı: [docs/tool_profiles.md](docs/tool_profiles.md). Provenance hiçbir profilde
  çıkarılmaz (`compact`'ta tek satır biçimi).

### Faz 3 uçtan uca demo (AD5941)

İstek: *"AD5941 için platform bağımsız bir register oku/yaz katmanı ve chip ID okuyan bir init fonksiyonu yaz;
SPI erişimi port katmanı üzerinden olsun."* Beklenen araç çağrı sırası (`examples/ad5941_demo/run_demo.py`
aynı diziyi MCP stdio üzerinden tekrarlar; `tests/test_demo.py` sırayı doğrular):

| # | Araç | Ne için | Örnek sonuç (kaynağıyla) |
|---|---|---|---|
| 1 | `platform_info` | cihaz, access_model, bus bilgileri, eksikler | AD5941, `spi`; SPI komut kodları `[ad5940.h:2952–2955]`; eksik: `spi_mode`, `phases` |
| 2–3 | `register_lookup` ADIID, CHIPID | adres, genişlik, alanlar | ADIID `0x0400` `[ad5940.h:176–177]`, 16 bit `[doğrulanmış türetme: … ad5940.c:852 … s. 28, Tablo 12]`; CHIPID `0x0404`, PARTID `[15:4]` |
| 4–8 | `doc_search` | erişim protokolü, CS high süresi, reset darbesi, kesme pinleri, AD5941 GPIO'ları | iki SPI işlemi `[s. 104]`; t10 = 80 ns `[s. 17, Tablo 4]`; reset ≥ 1 µs `[s. 14, Tablo 1]`; INT0 = GPIO0/3/6 `[s. 112]`; AD5941'de GPIO0–2 `[s. 122]` |
| 9 | `register_generate_header` | ID register'larının port üzerinden erişim kodu | `include/ad5941_regs.h`, `include/ad5941_regs_port.h` |
| 10 | `compile_check` | sürücü + üretilen header, iki toolchain | host gcc 13.3.0 ve arm-none-eabi-gcc 13.2 (`-mcpu=cortex-m4`): başarılı, 0 tanı (`-Wall -Wextra`) |
| 11 | `static_analyze` | kural kontrolü | config kurallarından 0 bulgu; cppcheck MISRA (kural metinsiz) ve clang-tidy bulguları raporlanır |

Ajanın yazdığı kod: `include/ad5941_port.h` (port sözleşmesi: CS yönetimi — port yönetir, iki işlemin her biri
boyunca aktif, arada en az t10 high; atomiklik — kilit kancası iki işlemin tamamını kapsar, RTOS'suz ortamda boş
olabilir; hatalar — SETADDR başarılı ikinci işlem başarısızsa adres işaretçisi belirsiz, port son adresi önbelleğe
almaz; gecikme µs/ms, reset pini, kesme pini bekleme veya callback; FIFO/kesme/ölçüm katmanları için yer),
`include/ad5941.h` ve `src/ad5941.c` (adres + genişlikle genel oku/yaz/oku-değiştir-yaz, `ad5941_init`: isteğe
bağlı reset, ADIID = 0x4144 `[s. 28, Tablo 12]` ve PARTID = 0x550 `[s. 28, Tablo 13]` kontrolü). Datasheet'te
yazmayan davranışlar (SPI mod numarası, çok baytlı verinin bayt sırası, reset sonrası ilk erişime kadar süre)
port belgesinde `FACT_MISSING` olarak durur; değer uydurulmadı. `test/` altındaki simülasyon portu sürücüyü host'ta
çalıştırır (`tests/test_demo.py`).

**Config:** demo ve AD5941 için `examples/ad5941_demo/tamga.yaml` (kökteki `tamga.yaml` örnek paket içindir;
`run_demo.py` varsayılan olarak demo config'ini kullanır, `--config` ile değiştirilebilir).

**Demo şu an onay bekliyor.** Register veri genişlikleri ve adres genişliği gerçek paketin `platform.yaml`'ında
yok: init'in bu önerilerini mühendis kendisi etkileşimli onaylamalıdır (aşağıdaki kural). Onaya kadar
`register_generate_header` AD5941 için erişim kodu üretmez (`FACT_MISSING`) ve `run_demo.py` "BLOCKED" yazıp 1 döner;
üretilmiş `include/ad5941_regs*.h` ve `demo_transcript.json` bu yüzden repoda değildir. Onaydan sonra:

```bash
uv run tamga platform init platforms/ad5941
```

```bash
uv run python examples/ad5941_demo/run_demo.py
```

`tests/test_demo.py` demoyu paketin **geçici bir kopyasında**, betikli test yanıtlarıyla onaylanmış genişliklerle
çalıştırır (yalnızca testlerde izinli).

### Kural: onay soruları yalnızca insan tarafından yanıtlanır

Ajan (Claude, Tamga'yı kullanan herhangi bir ajan veya bu depoda çalışan bir geliştirme ajanı) `platform init`'in
veya başka herhangi bir onay sorusunu **kullanıcı adına asla yanıtlamaz**. `user_input` provenance'ı bir insanın
kararı demektir; `corroborated → exact` kuralı bu onaya dayanır. Betikli girdi (`ScriptedPrompter`,
`--non-interactive` varsayımları) yalnızca testlerde ve geçici kopyalarda kullanılabilir; gerçek paketlerde
(`platforms/` altındaki, repoya giren `platform.yaml`'lar) kullanılamaz. Etkileşimsiz modda öneriler yazılmaz,
yalnızca raporlanır. Faz 3'te bu kural bir kez ihlal edildi (ajan AD5941 init sorularını yanıtladı); yazılan
değerler geri alındı.

**Hook'lar** (`tamga.core.hooks`; sözleşme mevcut, implementasyonlar Faz 4):

- Sunucu tarafı event'ler (`before_tool_call`, `after_tool_call`, `before_compile`,
  `after_compile`, `before_static_analysis`, `after_static_analysis`, `before_register_lookup`,
  `after_memory_profile`) MCP sunucusunda tetiklenir → her çalışma modunda çalışır.
- İstemci tarafı event'ler (`before_task`, `after_task`, `before_code_generation`,
  `after_code_generation`, `before_file_modify`, `after_file_modify`, `before_response`)
  yalnızca Tamga'nın kendi runner'ında (Faz 8) veya istemci hook adaptörüyle tetiklenir.
- Karar: `CONTINUE | WARN | BLOCK | REQUIRE_APPROVAL` + mesaj + kanıt; en kısıtlayıcı kazanır
  (`BLOCK > REQUIRE_APPROVAL > WARN > CONTINUE`); onay desteklenmiyorsa `REQUIRE_APPROVAL → BLOCK`.
- Hook Protocol'ü: `id`, `events`, `priority`, `hook_class` (critical | informational),
  `timeout_s`, `permissions`, `run(context) -> HookResult`. Critical hook hatası daima BLOCK.

**Skill'ler** (`tamga.core.skills`; şema mevcut, yükleyici planlanan): Agent Skills biçimi —
`SKILL.md`, `references/`, `examples/`, `scripts/`. Frontmatter yalnızca standart anahtarları
taşır (`name`, `description`, `license`, `compatibility`, `allowed-tools`, `metadata`); üst
düzeyde başka anahtar reddedilir. Tamga uzantıları standart `metadata` haritasının altında,
`tamga-` önekli anahtarlarla ve **yalnızca string** değerlerle durur; listeler virgülle ayrılır,
öğe başına argüman parantez içinde verilir (parantez içindeki virgüller bölmez):

```yaml
---
name: fake-ic-driver
description: Write a platform-independent driver for the fake IC using the port API.
metadata:
  tamga-version: "0.2.0"
  tamga-requires: "c-style (>=1.0,<2.0), base-rules"
  tamga-conflicts-with: "legacy-fake-driver"
  tamga-platforms: "fake_ic (FAKE-IC FAKE-IC2), other_pkg"
  tamga-recommended-tools: "register_lookup, compile_check"
  tamga-script-permissions: "scripts/check.py (read_workspace run_subprocess)"
---
```

Bilinmeyen `tamga-*` anahtarı reddedilir; başka araçlara ait anahtarlar olduğu gibi kalır.
Standart anahtarların tamamı (`name`, `description`, `license`, `compatibility`, `metadata`,
`allowed-tools`) kabul edilir.

#### Liste değerlerinin dilbilgisi (`ad (argüman)` biçimi)

`tamga-requires`, `tamga-conflicts-with`, `tamga-platforms`, `tamga-recommended-tools` ve
`tamga-script-permissions` aynı dilbilgisini kullanır (`tamga-version` tek bir sürüm dizgisidir):

```
değer    := "" | öğe ("," öğe)*
öğe      := " "* ad [" "* "(" argüman ")"] " "*
ad       := boşluk , ( ) dışında bir veya daha çok karakter
argüman  := ( ) dışında bir veya daha çok karakter; baştaki/sondaki boşluklar atılır
```

Kurallar:

- Öğeler virgülle ayrılır; **parantez içindeki virgüller bölmez** (sürüm aralığı `>=1.0,<2.0` için).
- Parantezler iç içe olamaz; her `(` kapanmalıdır; argüman boş olamaz.
- Boşluk olarak yalnızca boşluk karakteri geçerlidir; sekme ve satır sonu hatadır. Öğe ve `(`
  çevresindeki boşluklar serbesttir, **ad içinde boşluk olamaz**.
- `tamga-platforms` ve `tamga-script-permissions` argümanındaki değerler boşlukla ayrılır.
- `tamga-conflicts-with` ve `tamga-recommended-tools` argüman almaz.

Geçerli örnekler:

| Anahtar | Değer | Sonuç |
|---|---|---|
| `tamga-requires` | `"c-style (>=1.0,<2.0), base-rules"` | `c-style` `>=1.0,<2.0`; `base-rules` her sürüm |
| `tamga-requires` | `"c-style(>=1.0)"` | `(` öncesinde boşluk gerekmez |
| `tamga-platforms` | `"  fake_ic  ( FAKE-IC   FAKE-IC2 ) , other_pkg"` | kenar ve ara boşluklar serbest |
| `tamga-script-permissions` | `"scripts/check.py (read_workspace run_subprocess), scripts/fmt.py"` | ikinci script izinsiz |
| herhangi biri | `""` | boş liste |

Geçersiz örnekler (hata mesajı anahtar adını, 1 tabanlı sütunu ve sorunu söyler):

| Değer | Sorun | Mesaj (özet) |
|---|---|---|
| `"c-style (>=1.0"` | kapanmayan parantez | `metadata key 'tamga-requires': unclosed parenthesis at column 9 …` |
| `"a b)"` | eşi olmayan `)` | `')' without matching '('` |
| `"a (b (c))"` | iç içe parantez | `nested parenthesis is not allowed` |
| `"a,,b"`, `",a"`, `"a,"` | boş öğe | `empty item` |
| `"c style"` | ad içinde boşluk | `whitespace inside a name; separate items with ','` |
| `"a (b) c"` | `)` sonrasında metin | `unexpected text after ')'` |
| `"a ()"` | boş argüman | `empty argument '()'` |
| `"(x)"` | adsız argüman | `missing name before '('` |
| sekme / satır sonu içeren değer | yanlış boşluk | `tab or line break is not allowed; use spaces` |
| `"fake_ic (A, B)"` (`tamga-platforms`) | argümanda virgül | `metadata key 'tamga-platforms', item 'fake_ic': separate values inside '( )' with spaces, not ','` |
| `"register_lookup (fast)"` (`tamga-recommended-tools`) | argüman almayan anahtar | `this key takes no '(argument)'` |

Dilbilgisi hataları `MetadataSyntaxError`, değer hataları (bilinmeyen araç, geçersiz sürüm
aralığı, bilinmeyen izin) `MetadataValueError` olarak yükselir; ikisi de anahtar adını taşır.
Ayrıştırılmış görünüm `SkillFrontmatter.tamga` (`TamgaSkillMetadata`) ile alınır.

## 11. Test ve doğrulama

```bash
uv run ruff check .
```

```bash
uv run mypy --strict .
```

```bash
uv run pytest
```

Arama kalite eşikleri (sonuçlar görülmeden belirlendi, iki set için aynı): recall@5 ≥ 0.9,
MRR ≥ 0.8. Sentetik altın set (12 sorgu): recall@5 = 1.000, MRR = 1.000. Gerçek AD5941 datasheet'i
(isteğe bağlı, `TAMGA_AD5941_HEADER`/`TAMGA_AD5941_DATASHEET` ile): doğru cevaplar aramadan bağımsız
çıkarılır (register → `Name: X` satırının sayfası; alt bölüm başlığı → yer iminin sayfası).
Register seti 144 sorgu: recall@5 = 1.000, MRR = 0.993; bölüm seti 231 sorgu: recall@5 = 0.996,
MRR = 0.954 (Faz 2 sonunda 0.944 / 0.863). Faz 3'te düzeltilen zayıflık: doğal dil sorgusundaki kelimeler
identifier katmanına yükseltiliyordu. Kök neden backlog'da sanılandan farklıydı: `Data FIFO Word Format`'ta
`FIFO`'nun indekste hiç identifier karşılığı yok; sonuçları öne geçiren `Data`'ydı (bir alanın adı `DATA`
olduğu için "bilinen anahtar" sayılıyordu). Kural (`tamga.search.query.is_natural_language`): güçlü identifier
içermeyen ve iki ya da daha çok anlamlı kelimesi olan sorguda kelimeler bilinen anahtar diye yükseltilmez,
büyük harfli kelime yalnızca bir parça onu *tanımlıyorsa* identifier katmanına gider (`AFECON` evet, `FIFO`
hayır). Regresyon testleri: `test_natural_language_words_are_not_promoted_to_identifiers` (sentetik) ve
`test_real_ad5941_data_fifo_word_format_section_first` (gerçek, s. 92 ilk sırada).

`check_config` testleri gerçek harici araç çalıştırmaz (`which`/`run`/arama sağlayıcıları enjekte edilir).
Faz 3 araç testleri derleyici ve analizörleri **gerçekten** çalıştırır (`gcc`, `arm-none-eabi-gcc`, `cppcheck`,
`clang-tidy`); kurulu olmayan araç için ilgili test atlanır, eksik araç davranışı enjekte edilmiş `which` ile
test edilir. Gerçek AD5941 header'ı/vendor kodu bulunan makinede (bkz. `platforms/ad5941/README.md`) header'la
birebir adres/maske, cited_only, DEVICE_SPECIFIC ve uçtan uca demo testleri de çalışır. Testlerdeki tüm adres, sayfa, satır ve kodlar **açıkça sahtedir** (`FAKE-IC`,
`fake_ic.h`). Mimari testleri import yönünü, ürün adlarının yalnızca `constants.py`'de
yazıldığını ve her Python dosyasında modül docstring'i olduğunu denetler.

## 12. Yeni cihaz/MCU ekleme süreci

Hedef akış (Faz 2'den itibaren; Faz 1'de yalnızca şema ve iskelet vardır):

1. `platforms/<yeni_paket>/` altına cihazın tüm dokümanlarını koyun (alt klasör adları serbesttir;
   alışkanlık: SVD → `svd/`, vendor C header'ları → `headers/`, vendor sürücü kaynağı → `src/`, PDF'ler → `docs/`). Vendor
   dosyalarını repoya koymak istemiyorsanız `.gitignore`'a ekleyin; init onları `in_repo: false`
   işaretler, manifest yol + sha256 tutar.
2. `tamga platform init platforms/<yeni_paket>` çalıştırın (etkileşimsiz:
   `--non-interactive --device <ID> --kind <...> --access-model <...>`). Init dosyaları içerik ve
   parser skoruyla tanır, `platform.yaml`'ı üretir; kaynakta bulamadığı zorunlu bilgileri sorar
   (`--non-interactive` ile sormaz, tanınamayan zorunlu bilgi varsa 4 ile çıkar). Kullanıcı
   yanıtları `user_input` provenance'ıyla kaydedilir.
3. `tamga platform check` ile conformance'ı, `tamga platform reindex` ile indeksi doğrulayın.
4. Projenin `tamga.yaml`'ına paketi ve cihazı ekleyin, `tamga check-config` çalıştırın.

Core değişmez. Kod yalnızca **yeni bir dosya biçimi** için yazılır: yeni bir
`RegisterSourceParser`/`DocumentParser` bir entry point veya taranan dizin üzerinden eklenir.

## 13. Faz durumu: mevcut ve planlanan

| Faz | Kapsam | Durum |
|---|---|---|
| 1 | Foundation ve sözleşmeler; `check-config` | **mevcut** |
| 2 | `platform init`, doküman indeksleme, FTS5 arama; ilk paket (SPI harici entegre) | **tamamlandı** (kapanış: kabul kriterleri, metrikler ve backlog bu belgede) |
| 3 | Register, doküman, derleme araçları + ince MCP sunucusu; uçtan uca demo | **tamamlandı** |
| 4 | Hook'lar, skill'ler, kaynak denetimi | planlanan |
| 5 | Genişletilebilirlik kabul testi: MCU paketi | planlanan |
| 6 | Memory profiler | planlanan |
| 7 | Protocol analyzer, TinyML/DSP | planlanan |
| 8 | Kendi runner'ı, yerel modeller, Skill Manager, interaktif netleştirme | planlanan |
| 9 | Streamable HTTP, auth, workspace, Docker, CI | planlanan |

Fazı henüz belirlenmemiş planlananlar:

- **Bellek eşlemeli harici entegreler** (paralel/FMC bus üzerinden erişilen `peripheral_ic` +
  `memory_mapped`): şimdilik doğrulayıcı tarafından "henüz desteklenmiyor, planlanan" mesajıyla
  reddedilir.

Backlog (Faz 2 ve Faz 3 kapanışında belirlenen; Faz 2'nin "doğal dil sorgusu" maddesi Faz 3'te kapandı, §11):

| Konu | Ayrıntı | Hedef |
|---|---|---|
| Datasheet tablosu okunamayan register'lar | Erişim sütunu 152 datasheet register tablosunun 12'sinde okunamıyor (ADCCON, ADCFILTERCON, CLKSEL, GP0CON, HSOSCCON, INTCCLR, LPDACSW0, NSWFULLCON, PWRMOD, SEQCNT, SEQORDER, TRIGSEQ). Nedenler datasheet metninde: eksik satırlar (ADCCON'da bit 28–19, INTCCLR 22→17), bozuk erişim değeri (SEQCNT `R/W1`). Fail-closed: bu register'lar için datasheet'ten erişim çıkarılmaz. | bilgi / planlanan |
| Datasheet kendi içinde tutarsız | s. 28 Tablo 13: CHIPID reset `0x5502` (revizyon nibble'ı 2), aynı tabloda `Revision` alanının reset'i `0x3`. Demo sürücüsü revizyonu kontrol etmez, yalnızca raporlar. | bilgi |
| Bayt sırası ve SPI modu | Datasheet çok baytlı verinin bayt sırasını ve CPOL'u yazmıyor (yalnızca oktet içi MSB önce ve kenarlar, s. 17, s. 104); port belgesinde `FACT_MISSING`. Vendor kodu (`ad5940.c`) MSB baytı önce gönderiyor; bu `c_source`'tan şu an okunmuyor. | planlanan |
| `platform_info` full çıktısı büyük | AD5941'in 203 register'lık genişlik provenance'ı (`platform.yaml` ≈12 bin satır) full profilde çıktı limitini aşıyor (`OUTPUT_TOO_LARGE`, doğru davranış). Ortak dayanakların bir kez yazıldığı sıkıştırılmış provenance biçimi düşünülmeli. | planlanan |
| Pin fonksiyon tablosundaki cihaz sütunları | Datasheet s. 19–21, `Table 7. Pin Function Descriptions`: `AD5940` / `AD5941` sütunları bir pinin hangi pakette olduğunu söyler; şu an okunmuyor, o sayfalar `DEVICE_SPECIFIC` uyarısı almıyor. | planlanan |
| Header yorumu ↔ datasheet cihaz uygunluğu çelişkileri | `ad5940.h` satır 4004–4007: `AGPIO_Pin3`–`AGPIO_Pin6` için "only available on AD5941"; datasheet s. 122: "The AD5941 has three GPIO pins, GPIO0-GPIO2", s. 132: "GPIO5 is available on AD5940 only". Bu makrolar register değil kütüphane sabiti olduğu için `SOURCE_CONFLICT` üretmiyor. Header yorumlarındaki cihaz kısıtları çıkarılıp datasheet'teki ifadelerle karşılaştırılmalı. | planlanan |

Faz 3 kapanışında eklenenler (kullanıcı kararları): **datasheet register tabloları** (`tamga.platform.datasheet_registers`):
detay satırındaki reset değeri ve `Bit Descriptions` tablosundaki satır başına erişim (`R`, `R/W`, `W`, `R/W1C`)
`cited` olarak okunur. Tablo yalnızca satırlar en üst bitten bit 0'a boşluksuz/örtüşmesiz iniyorsa **tam** sayılır;
register'ın tamamı yalnızca tam tablo ve tüm satırlar `R` ise salt-okunurdur; alan erişimi satıra bit konumu ve
genişliğiyle eşlenir (adla değil). AD5941: 152 tablodan 140'ı tam okundu, 12'si okunamadı; header'daki 203
register'ın 133'ünün tam tablosu var, 11'inin tablosu okunamadı, 59'unun datasheet'te tablosu yok. Datasheet'e göre
salt-okunur 12 register: ADIID, CHIPID, STATSMEAN, DSWSTA, PSWSTA, NSWSTA, TSWSTA, SEQCRC, SEQTIMEOUT, DATAFIFORD,
FIFOCNTSTA, GP0IN. **Reset farkları** (karar (a)): yapısal kaynak ile datasheet satırı farklıysa
`register_lookup` iki değeri provenance'larıyla `conflicts`'te ve `SOURCE_CONFLICT` uyarısıyla döner;
`register_generate_header` o register için reset sabiti üretmez, iki değeri kaynaklarıyla yorumda gösterir;
`platform check` uyarı verir ve `coverage.json`'a (`datasheet_tables`, `reset_conflicts`) yazar. AD5941'de 144
karşılaştırılabilir register'ın 9'u (%6,2) farklı: ADIID, CHIPID, CALDATLOCK, PSWSTA, NSWSTA, INTCSEL1,
AFEGENINTSTA, CLKEN1, LOSCTST.

Faz 3'te **mevcut** olanlar: altı araç ve MCP stdio sunucusu (`tamga serve`), oturum kaydı, çıktı limiti ve
sayfalama, `c_source` kaynak türü ve fail-closed genişlik kuralı çıkarıcısı, init'te register adres/veri genişliği
önerisi (AD5941 için önerilen: adres 16 bit `[s. 104]`; 144 register `corroborated`, 59 `heuristic` — **mühendis
onayı bekliyor**, `platform.yaml`'da yok), `DerivedProvenance.method`,
`FACT_MISSING`, doğal dil sorgusu düzeltmesi, `examples/ad5941_demo/`.

Faz 2'de **mevcut** olanlar: `platform init/check/reindex/list`, `search`; ADI ve CMSIS header,
SVD, register_json ve PDF parser'ları; pypdfium2/pypdf backend'leri; FTS5 sağlayıcısı;
`MergedRegisterDatabase`; kapsama raporu; paket keşfi; conformance ve arama kalite testleri;
`platforms/ad5941/` paketi (gerçek ADI header'ından: 10 blok, 203 register, 668 alan, 4 SPI komut
kodu `exact`; register genişlikleri ve SPI modu/saat hızı kaynakta olmadığı için boş ve raporlu;
header'ın `REG_<BLOK>_` önekleri onay bekleyen öneri olarak `platform.yaml` yorumunda). Gerçek
datasheet (Rev. G) ile: 140/142 sayfa basılı numarasıyla eşlendi; `AFECON` araması tanım sayfasını
(`s. 25, Tablo 9`) ilk sırada döner; header'da olmayan 8 register (ör. `HSOSCCON`, `s. 135, Tablo 178`)
`cited_only` olarak raporlanır; `max_clock_hz = 12.5 MHz` (`s. 104`) onay bekleyen öneridir; SPI
modu datasheet'te açıkça yazılmadığı için boş kalır.

Faz 1'de **mevcut** olanlar: tüm Pydantic modelleri ve Protocol'ler; `config_loader` ve
`tamga check-config`; `platform list`; identifier normalizasyonu; arama sonuç birleştirme
(`fuse_hits`, `FederatedDocumentIndex`); hook sonuç birleştirme; plugin kayıt defterleri;
JSON log; `MCPServer` araç kaydı (gövdesiz); `supersedes` ve skill `metadata` şemaları.

## 14. Kararlar ve gerekçeler

1. **MCP Python SDK `>=2,<3`, sunucu `mcp.server.mcpserver.MCPServer`.** v1 bakım modunda;
   v2'de FastMCP `MCPServer` olarak yeniden adlandırıldı. Araç kayıt API'si (`tool(name=...)`,
   `list_tools`) aynı biçimde kaldı.
2. **src/ düzeni, tek Python paketi `tamga`.** İstenen `core/`, `sources/`, `search/`, `tools/`,
   `hooks/`, `skills/` klasörleri `src/tamga/` altında; `platforms/` ve `tests/` depo kökünde.
   Böylece platform paketleri (veri) koddan fiziksel olarak ayrı kalır.
3. **Hook/skill sözleşmeleri `core/` içinde, implementasyon klasörleri boş.** Config ve skill
   şeması bu tipleri kullandığı için sözleşme Core'da; `tamga.hooks`/`tamga.skills` yalnızca
   implementasyonları barındıracak.
4. **Birleştirme ve normalizasyon Core'da gerçekten implement edildi.** Bunlar sağlayıcıdan
   bağımsız sözleşme kurallarıdır ve test edilmeleri istenmişti; FTS5'e özgü hiçbir şey içermezler.
5. **Sürüm aralıkları PEP 440 sözdizimiyle (`packaging`).** `>=1.0,<2.0` gibi semver uyumlu
   aralıkları karşılar, ek bağımlılık hafiftir; `^`/`~` operatörleri desteklenmez.
6. **FTS5 yokluğu çıkış kodu 3.** "Eksik harici araç" sınıfına en yakın kod; trigram yokluğu
   yalnızca uyarıdır (kısmi identifier araması zayıflar ama çalışır).
7. **Toolchain/analizörde `required` alanı.** Örnek config'in hedef derleyicisi olmayan bir
   makinede de 0 dönebilmesi için; zorunlu olmayan eksik araç uyarıdır.
8. **Ayrı `NOT_IMPLEMENTED` (9) çıkış kodu.** Fazı gelmemiş komutların tümü (`serve` dahil) 9
   ile çıkar; tablodaki 2–7 kodları yalnızca gerçek hataları ifade eder, böylece betikler
   "henüz yok" ile "başarısız" durumunu ayırt edebilir.
9. **Device uyumluluk kuralları katı:** `mcu` ⇒ `memory_mapped`, `peripheral_ic` ⇒ `spi|i2c`.
   Bellek eşlemeli harici entegreler "henüz desteklenmiyor, planlanan" mesajıyla reddedilir.
10. **`register_json`'da sayfa = `pdf_page` veya `printed_page`'den en az biri.** İkisi de
    kaynağı tekil olarak gösterir; mühendis hangisini görüyorsa onu yazar.
11. **`chunk_id` doğrulayıcıda yeniden hesaplanır.** Kararlılık sözleşmesi model düzeyinde
    zorlanır; idempotent upsert buna dayanır.
12. **Kayıt defterleri tür kontrolü yapar.** `runtime_checkable` Protocol yalnızca öznitelik
    varlığına bakar; register/doküman kayıt defterleri ayrıca `source_kinds`'ın yapısal / PDF
    olduğunu doğrular, böylece iki taraf kayıtta da karışmaz.

13. **pypdfium2 `==5.14.0`'a sabit.** `get_page_label()` bu sürümde var; `get_toc()` dönüş tipi
    sürümler arasında değiştiği için sürüm sabittir. pypdf yedek backend'dir ve aynı testlerden geçer.
14. **Register dışı kaynak bilgileri `RegisterParseResult`'ta, tipli ve provenance'lı.** (§15'te
    onaylanan değişiklik 2.) Serbest sözlük yoktur; önek adayları normalizasyona doğrudan girmez,
    init kullanıcıya önerir.
15. **register_json provenance'ı `dosya:satır` + datasheet kimliği.** Sayfa konumlayıcısı PDF dışı
    provenance'ta geçersiz olduğu için atfedilen sayfa, provenance'ın gösterdiği JSON satırında durur;
    güven `exact` kalır.
16. **Datasheet'ten önerilen bus değerleri onaysız yazılmaz.** Etkileşimsiz modda öneri (sayfa
    atfıyla) rapora ve `platform.yaml` yorumuna girer, alan boş kalır.
17. **Güçlü identifier'lar tam metne gitmez.** Olmayan bir register adı BM25 ile "benzer" sonuç
    üretmesin diye; büyük harfli tek kelimeler (`ADC`) hem identifier hem metin olarak aranır.
18. **Paket başına bir FTS5 veritabanı ve sağlayıcı.** İndeks paketle birlikte `.index/`'te durur;
    çok paketli aramada sağlayıcılar farklı id'lerle (`fts5:<paket>`) RRF ile birleşir.
19. **`in_repo` git'e sorulur.** `git check-ignore` dosyayı yok sayıyorsa `in_repo: false`; böyle bir
    dosyanın yokluğu `platform check`'te uyarıdır, `in_repo: true` dosyanın yokluğu hatadır.
20. **Belirsiz revizyon uyarısının kodu `SOURCE_CONFLICT`.** "İki kaynak hangisinin geçerli olduğunu
    belirlemiyor; kullanıcıya ikisini de göster" anlamı en yakın mevcut koddur.
21. **Araç sonucu MCP'de iki kez: JSON metin ve `structuredContent`.** Araçlar `structured_output=False` ile
    kayıtlıdır, çünkü `compact` profilde provenance yapısal değil tek satır dizgidir ve tek bir çıktı şemasına
    uymaz; `isError` hata zarfında işaretlenir ama hint içerikte kalır.
22. **Genişlik: iki bağımsız kaynak + onay = `exact`.** Vendor kuralı (`ad5940.c`) ve datasheet reset değeri
    hane sayısı birbirinden bağımsız iki kaynaktır; ikisi bir register'da çelişkisiz uyuşur ve kullanıcı onaylarsa
    genişlik `corroborated` (exact) olarak kaydedilir. Yalnızca biri varsa `heuristic`. Tek bir çelişki tüm öneriyi
    geri çeker; kural yalnızca gözlenen aralıkları kapsar (vendor'ın açık uçlu `else` dalı yalnızca header'da
    gözlenen ve aralığın altındaki register'lara uygulanır). Genişlik alanların en yüksek bitinden **tahmin
    edilmez** (yalnızca alt sınır verir).
23. **Port sözleşmesi metni.** "Bir register erişimi = bir port çağrısı = tek CS çevrimi" yerine "bir port
    çağrısı, bölünmez işlem; CS çevrimi sayısı cihaza özgü" (AD5941 datasheet s. 104 iki işlem tanımlar). Şema
    değişmedi.
24. **Bellekteki header'lar önce.** `compile_check`'e verilen header'ların dizinleri, config'in include
    dizinlerinden önce gelir; aksi halde diskteki eski bir kopya derlenebilirdi.
25. **Salt-okunur: herhangi bir kaynak yeter.** Bir register'ı veya alanı herhangi bir kaynak salt-okunur diyorsa
    (kullanıcı kararı; cited datasheet tablosu dahil) yazma yardımcısı üretilmez; yorum salt-okunurluğu söyleyen
    kaynağı atfeder (`/* ADIID is read-only per [AD5940/AD5941 datasheet Rev. G, s. 28, Tablo 12]: … */`).
    Yapısal kaynak `read-write`, datasheet tablosu salt-okunur diyorsa salt-okunur kazanır ve `SOURCE_CONFLICT`
    uyarısı verilir. İki kaynak farklı erişim değeri söylüyorsa
    `SOURCE_CONFLICT` (o register'a hiçbir şey üretilmez). Erişim hiçbir kaynakta yoksa yazma fonksiyonu üretilir
    ama "access stated by no structural source" yorumu ve zarfta `FACT_MISSING` uyarısıyla işaretlenir.
26. **Ajan onay sorularını yanıtlamaz** (kullanıcı kararı; §10 "Kural"). Betikli girdi yalnızca testlerde.
28. **Eksik kaynağa dayanan bilgi taşınmaz** (kullanıcı kararı). Init, önceki `platform.yaml`'dan yalnızca
    dayandığı dosyalar hâlâ mevcut ve aynı olan bilgileri taşır; araçlar da yükleme anında aynı kontrolü yapar,
    böylece elle düzenlenmiş bir `platform.yaml` eksik bir kaynağın bilgisini geri getiremez.
29. **Önceki onaylar sorulmadan yeniden kullanılmaz** (kullanıcı kararı). `--non-interactive`'de sorulamadığı için
    korunur ve uyarıyla listelenir (ajanın kararı; onaylanmadı, bkz. faz raporu).
30. **Onay tek kayıt** (kullanıcı kararı): `decisions` + referans; AD5941 için onaylı bir kopyada `platform.yaml`
    ≈12.000 satırdan ≈4.600 satıra iner (kalanlar register başına kendi dayanakları: header satırı ve datasheet
    sayfası). Küçük aralık eşlemeleri tek satır yazılır.
27. **Reset farkı = çelişki (karar (a)).** Header'ın reset değeri bu paket için toptan güvenilmez sayılmadı
    (farklılık oranı %6,2); yalnızca farklı olan register'larda iki değer yan yana gösterilir, hiçbiri seçilmez
    ve reset sabiti üretilmez. Datasheet değeri `cited` kalır; yapısal değer `exact` kalır ama tek başına sunulmaz.

## 15. Açık sorular

### Karara bağlananlar

| Soru | Karar | Uygulama |
|---|---|---|
| Bellek eşlemeli harici entegreler (`peripheral_ic` + `memory_mapped`) desteklenmeli mi? | Şimdilik hayır; planlanan | Doğrulayıcı "not supported yet (planned)" mesajıyla reddeder; §13'te planlananlar listesinde |
| "En yeni revizyon" nasıl belirlenir? | `platform.yaml`'da açık `supersedes` alanıyla | `SourceEntry.supersedes` + şema doğrulaması + arama filtresinde çözüm (`RevisionIndex`) mevcut; init revizyon sırasından öneri yapar, kullanıcı onaylar |
| Tamga skill uzantıları nerede durur? | Standart `metadata` haritasının altında, `tamga-` önekli, yalnızca string değerli | `SkillFrontmatter` + `TamgaSkillMetadata`; üst düzey uzantı anahtarları reddedilir |
| Liste değerleri hangi biçimde yazılır? | `ad (argüman)`, virgülle ayrılmış (onaylandı) | Dilbilgisi §10'da; hatalar anahtar adı + sütun + sorunla raporlanır |
| `partial_identifier` ters yönde de kısmi sayılmalı mı? | Evet, yalnızca token sınırlarında: aday, sorgunun ardışık token dizisine birebir eşitse | `MatchKind.PARTIAL_REVERSE`; katman içinde `partial_forward`'ın altında; `CR`/`SR` gibi kısa adların gürültü üretmediği testli (kural 6) |
| Var olmayan register için kısmi eşleşmeler ne olur? | Sonuç olarak dönmez; yalnızca `REGISTER_NOT_FOUND` ile "en yakın adaylar" listesinde | `resolve_register_name` + `register_not_found_error(..., closest)`; "olmayan register için yanlış pozitif yok" testi |
| Fazı gelmemiş komutlar hangi kodla çıkar? | Ayrı `NOT_IMPLEMENTED = 9`; tablodaki kodlar yalnızca gerçek hatalarda | `platform init/check/reindex`, `search`, `serve` → 9 (`serve` gerçek config/araç hatasında 2/3) |
| Toolchain sürüm uyuşmazlığı engelleyici mi? | `compile_check` yine derler, `partial` + uyarı, gerçek sürüm provenance'ta; toolchain başına `version_policy: warn \| block` (varsayılan `warn`) | Şema alanı mevcut; `check-config` politikaya uyar; `block` engellemesi Faz 4 `before_compile` kritik hook'u |
| `ECAP[1]`, `ECAP1` ile eşdeğer mi? | Otomatik değil; yalnızca kaynak açıkça tanımlıyorsa (ör. SVD dim/dimIndex) alias olarak, provenance'ıyla | `IdentifierAlias` + `AliasTable`; aksi halde en fazla `partial` / `index_unverified` + "index mapping not verified" uyarısı (kural 7–8) |

### Onaylanıp uygulanan sözleşme değişiklikleri (Faz 2, ayrı commit)

| # | Değişiklik | Koşul / ayrıntı | Uygulama ve test |
|---|---|---|---|
| 1 | `ParseContext.source_kind: SourceKind \| None` | manifestteki tür parser'a gider; parser yalnızca boşsa tahmin eder, doküman dışı türü reddeder | `pdf_parser`; paket kurucudaki `model_copy` kaldırıldı — `test_parser_uses_the_recorded_kind` |
| 2 | `RegisterParseResult`'a tipli `blocks`, `command_codes`, `aliases`, `prefix_candidates` | serbest sözlük yok; her öğe kaynak kökenli provenance zorunlu; önekler normalizasyona doğrudan girmez, init önerir, kullanıcı onaylarsa `platform.yaml`'a yazılır; `SourceHints`/`HintingRegisterParser` kaldırıldı | parser'lar tek `parse()`; init önek sorusu — `test_register_parse_result_facts_need_source_provenance`, `test_rejected_prefixes_are_not_written`, `test_confirmed_prefixes_and_latest_revision` |
| 3 | `SourceEntry.supersedes_provenance: Provenance \| None` | yalnızca `supersedes` varken; `tool_run` kökenli olamaz; kullanıcı onayı `user_input`, varsayım boş | init + yeniden init'te korunur — `test_supersedes_provenance_rules`, `test_previous_revision_decision_is_kept` |
| 4 | `DeviceDefinition.name: Sourced[str] \| None` | düz metin reddedilir | `--device-name` / soru → `user_input` — `test_device_name_is_sourced` |
| 5 | `SourceKind.PDF_USER_GUIDE` (`user guide` etiketi) | `pdf_identity` *user guide*'ı bu türe eşler | `test_user_guide_kind`, `test_kind_from_title_is_certain` |
| 6 | `probe_fts5` → `tamga.search.fts5_probe`; config yükleyici kayıtlı `SearchProvider`'ların `health()`'ini kullanır | `core.registry.discover_search_providers()` (entry point `tamga.search_providers`); trigram uyarısı için `ProviderHealth.warnings` eklendi | `test_config.py` sağlayıcı enjeksiyonu, `test_config_loader_no_longer_offers_an_fts5_probe` |
| 6b | `SearchProviderKind` kaldırıldı; `search.providers: list[str] \| None` | serbest kimlik, yükleme sırasında kayıtlı entry point'lere göre doğrulanır; varsayılan: keşfedilen tümü; Core'da "fts5" hiç geçmez | `test_unregistered_search_provider_id_is_a_config_error`, `test_without_providers_key_every_discovered_provider_is_checked`, `test_search_provider_ids_are_validated`, `test_core_never_names_a_search_engine` (istisnasız) |
| 8 | `WarningCode.DEVICE_SPECIFIC` (hata değil uyarı kodu) + `SearchResult.device_notes` (`DeviceApplicability`) | `EnvelopeWarning.code: ErrorCode \| WarningCode`; `ToolError` uyarı kodu taşıyamaz; uyarı zarfın `warnings`'inde, `status` ok kalır; paketin kendi cihazına ait kısıt yalnızca not | `search_service`, `check.py` — `test_device_specific_is_a_warning_code_not_an_error`, `test_device_specific_content_is_flagged_in_check_and_search` |
| 9 | Yollar `platform.yaml` ve provenance'ta pakete göreli, `/` ayırıcılı, asla mutlak; dosya kimliği hash | `core.provenance.package_relative`: `\` → `/`, mutlak yol (`/x`, `C:\x`, `\\sunucu`) ve `..` reddedilir; `SourceEntry.path` her OS'ta `/` ile serileşir; `DocumentProvenance.file` aynı kurala uyar. Önerimden farkı: öneri yalnızca `SourceEntry.path` serileşmesiydi; karar mutlak yol ve paket dışına çıkmayı da yasaklıyor ve provenance'ı kapsıyor. Dosya kimliği `SourceEntry.sha256` (ve provenance'taki `source_hash`); `source_hash` provenance'ta zorunlu yapılmadı (elle yazılan provenance'lar için), conformance dosya hash'ini manifestle karşılaştırır | `manifest_io.portable_paths` kaldırıldı — `test_paths_are_package_relative_with_slashes`, `test_absolute_or_escaping_paths_are_rejected`, `test_manifest_source_paths_are_written_with_forward_slashes` |
| 7 | `CoverageEntry.block: str \| None` + `unassigned_reason` | blok boşsa neden zorunlu, blok doluysa neden yasak, boş dizgi blok yasak | `check.py` (`DOCUMENT_ONLY`, `NO_BLOCK_IN_SOURCE`) — `test_coverage_entry_block_or_reason`, `test_cited_only_entry_explains_its_missing_block` |

Core hiçbir arama motorunu adıyla anmaz ("fts5" dizgesi Core'da geçmez); motor mantığı ve
`sqlite3` importu da yoktur.

### Onaylanıp uygulanan sözleşme değişiklikleri (Faz 3)

| # | Değişiklik | Ayrıntı | Test |
|---|---|---|---|
| F3-1 | `RegisterLookupItem.access_model: Sourced[AccessModel]`, `data_width: Sourced[int] \| None` | `data_width` yoksa zarfta `FACT_MISSING` (neden yazılı) ve o register'a erişim kodu üretilmez | `test_lookup_returns_sourced_facts_and_access_model`, `test_lookup_without_width_warns_fact_missing` |
| F3-2 | `PlatformInfoItem.bus_protocol`, `register_addressing`, `missing_facts`, `sources` | başlangıç sorunları zarfın `warnings`'inde (yeni model tipi eklenmedi) | `test_platform_info_profiles`, `test_missing_toolchain_is_reported` |
| F3-3 | `DocSearchItem(SearchResult)` + `text`, `text_truncated`; `DocSearchOutput = ResultEnvelope[DocSearchItem]` | core `SearchResult` değişmedi; kısaltma sayfa bilgisini değiştirmez | `test_doc_search_profiles_shorten_text_but_never_pages` |
| F3-4 | `WarningCode.FACT_MISSING` | uyarı-only, hint: değer uydurulmadı, doc_search ile bul | `test_spi_header_rules` |
| F3-5 | `serve` çıkışı: yalnızca 2 (config okunamaz/şema geçersiz) | eksik araç/paket stderr + `platform_info`; stdout'a tek satır gitmez | `test_serve_starts_despite_missing_tool`, `test_stdout_carries_only_mcp_messages_even_with_startup_problems` |
| F3-6 | Port sözleşmesi metni (CS çevrimi cihaza özgü) | `PortApiConfig` docstring, `tamga.yaml` yorumu, §7 | — (yalnızca metin) |
| F3-7 | `SourceKind.C_SOURCE` + `is_reference_code`; `is_structural` artık referans kodunu dışlar | register parser kayıt defterine girmez, aranmaz; init tanır (`content_signature`) | `test_c_source_is_reference_code_not_a_register_source`, `test_init_records_corroborated_widths_from_vendor_code_and_datasheet` |
| F3-9 | `PlatformManifest.decisions: list[DecisionRecord]` + `DecisionRefProvenance` (`origin: decision`) + `PlatformManifest.resolve` | onay tek kayıt, bilgiler referans verir; `DecisionRecord`'a onaylanan şemaya ek olarak `context`, `applies_to`, `rule` eklendi, `method` kayıtta değil bilgide durur (register başına farklı olabildiği için) | `test_one_decision_record_referenced_by_every_width`, `test_decision_references_are_checked`, `test_decision_record_shape` |
| F3-8 | `DerivedProvenance.method` (`computed` \| `corroborated` \| `heuristic`) + `conflicts` | corroborated doğrulayıcısı: ≥2 farklı dosyadan document dayanağı, `user_input` onayı, çelişki yok | `test_each_derivation_method_has_its_confidence_and_short_form`, `test_corroborated_is_rejected_without_two_sources_confirmation_or_with_conflict` |

### Açık kalanlar

Şu anda onay bekleyen öneri yoktur.

## 16. Doğrulanması gereken dış API noktaları (TODO(verify))

Kapananlar (`tests/test_pdf_backends.py` gerçek PDF'le doğrular):

- pypdfium2 5.14.0: `get_metadata_dict(skip_empty=...)` → `{"Title": ...}`; `get_toc()` →
  `PdfBookmark` üreteci (`level`, `get_title()`, `get_dest().get_index()` sıfır tabanlı).
- pypdfium2 5.14.0: `get_page_label(index)` `/PageLabels` etiketini, tanımsızsa boş dizgi döner.
- pypdf 6.x: `PdfReader.page_labels` her sayfa için dizgi döner; katalogda `/PageLabels` yoksa
  ondalık etiket *uydurur*, bu yüzden backend kataloğu kontrol edip `None` döner.

Açık:

- `c_source` genişlik kuralı deseni tek bir vendor dosyasından (ad5940lib `ad5940.c`, sha256 `da5a5904…`)
  çıkarıldı (`src/tamga/sources/c_source.py`); başka vendor kodları "tanınmadı" olarak raporlanır.
- tiarmclang tanılama çıktısı bu ortamda yoktu; clang biçimi metin olduğu varsayıldı
  (`src/tamga/tools/compile.py`).
- `claude mcp add … --scope project -- <komut>` sözdizimi Claude Code belgesine göre yazıldı; bu ortamda Claude
  Code CLI bulunmadığından kayıt `run_demo.py` ile (aynı stdio sunucusu, MCP Python SDK istemcisi) doğrulandı.
- ADI header desenleri tek bir vendor header'ından (ad5940lib 0.2.1) çıkarıldı
  (`src/tamga/sources/registers/adi_header.py`); başka ADI header'larıyla doğrulanmalı.
- Gerçek AD5941 datasheet'i (Rev. G, 142 sayfa) ile doğrulandı: `TAMGA_AD5941_HEADER` ve
  `TAMGA_AD5941_DATASHEET` verilince entegrasyon testi çalışır ve geçer. Datasheet'in gösterdiği ve
  düzeltilen noktalar: altbilgi `analog.com Rev. G | 12 of 142` ("Page" kelimesi yok), outline
  başlıkları numarasız, PDFium yumuşak tireyi `U+FFFE` olarak verir, bölüm başlıklarındaki parça
  numaraları (`… AD8233 FOR BIOIMPEDANCE`) tanım değildir.
