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
  register'da uyuşur; iki kaynağın uyuştuğu 144 register'ın genişliği kullanıcı onayıyla
  `corroborated` (`exact`), yalnızca vendor kuralına dayanan 59 register'ınki `heuristic` olarak
  `register_addressing.data_width_overrides`'ta durur. Dosya yokken bu değerler kayıtlı halleriyle korunur.
