# AD5941 platform paketi

- `docs/ad5940-5941.pdf` — AD5940/AD5941 datasheet Rev. G (repoda, `in_repo: true`).
- `headers/ad5940.h` — ADI ad5940lib header'ı. Lisansı yeniden dağıtıma izin vermediği için repoda
  **yoktur** (`in_repo: false`). Klonladıktan sonra
  <https://github.com/analogdevicesinc/ad5940lib> deposundaki `ad5940.h` dosyasını bu klasöre koyun;
  `platform.yaml` dosyanın sha256'sını tutar, `tamga platform check` farklı bir sürümü hata olarak
  bildirir.
- Header yokken `tamga platform init` header kaydını ve ondan gelen blokları/komut kodlarını korur
  (uyarı verir); register veritabanı ve `exact` kapsama ise header konunca oluşur.
- `src/ad5940.c` — aynı depodaki ADI sürücü kaynağı (sha256 `da5a5904…`). Lisansı aynı nedenle repoda
  **yoktur** (`in_repo: false`, `kind: c_source`). Register üretmez ve aranmaz; yalnızca register
  genişliği kuralı okunur (`ad5940.c:852, 860, 949, 974`: `0x1000..0x3014` → 32 bit, altı → 16 bit).
  Datasheet'in register detay satırlarındaki reset değeri hane sayısı (4/8) bu kuralla 152/152
  register'da uyuşur.
- **Onay bekleyen:** register veri genişlikleri (`data_width_overrides`) ve adres genişliği (16 bit, s. 104)
  henüz `platform.yaml`'da **yok**. Mühendis `tamga platform init platforms/ad5941` komutunu etkileşimli
  çalıştırıp önerileri kendisi onaylamalıdır; init, iki kaynağın uyuştuğu register'ları `corroborated`,
  yalnızca vendor kuralına dayananları `heuristic` olarak önerir. Onaylar yapılana kadar
  `register_generate_header` bu paket için erişim kodu üretmez (`FACT_MISSING`).
