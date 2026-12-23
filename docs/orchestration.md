# Local AI orchestrator tasarımı

## Donanım ve seçimler

RTX 3050 Laptop GPU (6 GB VRAM), yaklaşık 16 GB RAM ve mevcut MiMo 9B modeli için bir Python worker kullanılır. Beş rol vardır, ancak Python aynı anda yalnızca bir çıkarım veya bir onaylı araç işlemi yürütür. Bu, 6 GB VRAM üzerinde birden fazla ağır modelin aynı anda çalışmasını önler. Ollama'da tek paralel istek ve tek yüklü model ayarları mevcut sistemde doğrulanmıştır. Kısa context, paralellik ve KV-cache bellek kullanımı için [Ollama FAQ](https://docs.ollama.com/faq) ve [context uzunluğu dokümantasyonu](https://docs.ollama.com/context-length) esas alınmıştır.

Python, SQLite ve Pydantic yeterlidir. Daha sonra LangGraph'a geçmek gerekirse mevcut durum geçişleri, görev checkpoint'leri ve araç sonuçları kullanılabilir. Tasarım araştırmasında [kalıcı state/checkpoint](https://docs.langchain.com/oss/python/langgraph/persistence), [kesintiden devam ve idempotent işlemler](https://docs.langchain.com/oss/javascript/langgraph/interrupts), [sınırlı döngü](https://docs.langchain.com/oss/javascript/langgraph/errors/GRAPH_RECURSION_LIMIT) ve [deterministik guardrail](https://docs.langchain.com/oss/python/langchain/agents) ilkeleri incelenmiştir.

## İşleyiş

```mermaid
flowchart TD
    A[SQLite görev kuyruğu] --> B[Python worker]
    B --> C[Supervisor: plan veya doğrudan sonuç]
    C --> D[Doğrula ve planı kaydet]
    D --> E[Uzman iş paketi]
    E --> F[JSON kararını denetle]
    F --> G{Araç gerekiyor mu?}
    G -->|Evet| H[Onay gerekiyorsa bekleyen kayıt]
    H -->|Beklemede| A
    H -->|Onay veya ret| I[Araç sonucunu kaydet]
    I --> E
    G -->|Bitti| J{Plan adımı kaldı mı?}
    J -->|Evet| E
    J -->|Hayır| K[Supervisor kanıt incelemesi]
    K -->|Sınırlı düzeltme| D
    K -->|Sonuç| L[Rapor ve dosyalar]
    F -->|Sınır veya hata| M[Kısmi rapor ve duruş]
```

- Supervisor bir plan ürettiğinde Python planı kaydeder ve uzmanları sırayla çalıştırır. Her ara araç çağrısı aynı iş paketinin devamıdır. Her rolün JSON şemasında yalnızca geçerli eylemler vardır. Uzmanlar plan oluşturamaz veya görev devredemez. Rol bazlı araç kuralları varsayılan olarak açıktır.
- Her plan işi hedef ve kabul ölçütü taşır. Sonraki uzman yalnızca önceki adım başarıyla tamamlandığında çalışır. Kısmi/engellenmiş adım, kalan sıralı adımları atlayıp Supervisor incelemesine döner. Planlar ve düzeltmeler sınırlıdır.
- Modelin JSON kararı SQLite'a araç yan etkisinden önce yazılır. Tamamlanan araç onayları tekrar çalıştırılmaz; kesintiye uğramış terminal işlemleri otomatik olarak yeniden yürütülmez. Dosya yazımı aynı içerik için idempotent, değişik içerik için atomik dosya değişimi kullanır.
- Hatalı JSON veya rol kararı geri bildirimle sınırlı tekrar denenir; bekleme üstel artar. Deneme sayıları SQLite'ta saklandığı için servis tekrar başlasa da sıfırlanmaz. Eksik model / geçersiz context gibi kalıcı hatalar gereksiz tekrar edilmez.
- Aynı normalize edilmiş eylem, aynı durumdaki iş devri, başarısız araç zinciri, reddedilmiş/sona ermiş onayın yeniden istenmesi ve tekrarlanan araç kanıtı kontrol edilir. Toplam çağrı, adım, token ve süre bütçesi her uygun sınırda denetlenir. Token bütçesi, Ollama'nın son yanıtında dönen gerçek sayaçlarla kontrol edilir; son çağrının giriş tokenları önceden kesin bilinmediği için tek bir çağrının sonunda sınır aşılabilir, ancak yeni çıkarım başlatılmaz. Eksik/başarısız test kanıtı başarılı olarak işaretlenmez. Sınırda durulursa o ana kadarki adımlar kısmi rapora aktarılır.
- Onay bekleyen görev SQLite'ta saklanır. Worker başka bir hazır iş seçebilir. Onay süresi dolarsa model bunu gerçek araç sonucu olarak alır. Duraklatılmış, geleceğe zamanlanmış ve onay bekleyen işler kuyruk seçimine girmez. Yeniden başlatma sonrası tamamlanmamış çıkarım yeni bir deneme olarak sayılır.
- Ajan başına amaç, son gerekli sonuçlar, kabul ölçütleri, plan ve doğrulama hataları gönderilir. Geçmiş character bütçesi ve çıkış token rezervi ile sınırlanır. Büyük sonuçlar workspace dosyalarında ve veritabanında kalır. Worker her istekte sadece kendisine atanan işi yapar; kullanıcı hedefi arka plan bilgisi olarak verilir.
- Acil durdurmada worker yeni görev almayı bırakır, sıradaki ve aktif görevler iptal edilir, çalışma dosyaları korunur. Normal duraklatma, mevcut model/araç adımının güvenli sınırında devreye girer. Kuyruğun duraklatma durumu SQLite'ta kalır. Görev süresi ilk başlatıldığı andan itibaren onay/bekleme dahil hesaplanır.

## Model belleği ve çıkarım

Panelde **Ollama ayarları** bölümündeki API profili:

| Ayar | Başlangıç |
|---|---:|
| Context | 8192 |
| Uzman çıkışı | 2048 token |
| Supervisor çıkışı | 1400 token |
| Temperature | 0.2 |
| Keep alive | 300 saniye |
| Model değişiminde önceki yönetilen modeli boşalt | Açık |
| Boş kuyruğa geçildiğinde hemen boşalt | Kapalı |
| Supervisor düşünme | Auto, model varsayılanı |
| Uzman düşünme | Off, model destekliyorsa |
| Bellek hatasında context azalt | Açık, en fazla 2 azaltma; minimum 2048 |

`keep_alive` değerini `-1` yaparak modeli süre sınırı olmadan bellekte bırakabilir, `0` ile her çağrıda hemen çıkarabilirsin. Beş dakikalık varsayılan süre, ardışık uzman adımlarında aynı modeli tekrar yükletmeden çalıştırırken bilgisayarın uzun süre boşta kalması halinde VRAM'i serbest bırakır. Model yöneticisi `/api/ps` ile bellekteki modelleri, `/api/show` ile düşünme yeteneğini sorgular ve farklı yönetilen model gerektiğinde `/api/generate` ile önceki modeli boşaltır. Aynı modelde sadece yeni çağrı gönderilir. Ollama'nın dışındaki uygulamalar başka modelleri kullanıyorsa, worker yalnızca tanıdığı/yönettiği modellerin belleğine müdahale eder. Ollama'nın kendi scheduler'ı kalan yerleşimi yönetir. [Ollama API chat](https://docs.ollama.com/api/chat), [bellek ve paralellik](https://docs.ollama.com/faq), [aktif modeller](https://docs.ollama.com/api/ps).

Bu ayarlar uygulama istekleri için geçerlidir ve yeni görevlere snapshot olarak atanır. Ollama'nın systemd servis ayarları ayrı sayfada gerçek `systemctl show` değerleriyle gösterilir. `OLLAMA_CONTEXT_LENGTH`, `NUM_PARALLEL`, `MAX_LOADED_MODELS`, `FLASH_ATTENTION`, `KV_CACHE_TYPE`, `KEEP_ALIVE`, `MAX_QUEUE` ve `LOAD_TIMEOUT` düzenlenebilir. Yönetici kimlik doğrulaması (Polkit) ile yalnızca `zz-local-ai-dashboard.conf` drop-in dosyası oluşturulur; mevcut override korunur. Uygulama işlemi sürerken worker bakım modundadır. Yeniden başlatma başarısız olursa önceki drop-in geri yüklenir. Bu geliştirme sırasında servis global ayarları değiştirilmedi. 6 GB VRAM için bir paralel istek, bir yüklü model ve q8_0 KV cache başlangıç önerisidir. API profili sunucunun varsayılan context'inden bağımsızdır.

## Ayarların yönetimi

- **Orchestrator:** kaynak, bütçe, planlama, yeniden deneme, context geçmişi, onay süreleri, döngü önleme, araç çıktı sınırları ve Docker CPU/RAM/süre kotaları. Tüm Pydantic politika alanları otomatik oluşturulan formlarda düzenlenebilir.
- **Ollama ayarları:** API isteği profili, model kalıcılığı, örnekleme, düşünme ve bellek fallback; systemd servis ayarları ayrı bölüm.
- **Ajanlar ve ayarlar:** rol model ataması ve prompt düzenleyicisi.
- Proje ayarları `config/environment.yaml`, `config/models.yaml` ve `prompts/` altında saklanır. Görev başlangıcında tüm ilgili değerler SQLite'a snapshot olarak yazılır. PID, ağ izolasyonu, çalışma alanı sınırı ve onay politikası model tarafından değiştirilemez.
- Servis ve worker'ın aynı anda ikinci örneğinin açılmasını çalışma dizinindeki dosya kilidi engeller.

## Test

`source scripts/env.sh && python -m pytest -q tests`

Testler gerçek veritabanının geçici kopyası üzerinde plan sırası, onay beklerken başka görevin ilerlemesi, komutun onaylanmadan çalışmaması, tekrar sınırı, restart sonrası deneme sayacı, model geçişi ve rol şeması doğrulamalarını kapsar. Gerçek MiMo denemelerinde token ve model yükleme süreleri görev geçmişine kaydedilir. GPU üzerinde model değiştirme testi farklı uzman modelleri yüklendiğinde ayrıca yapılabilir.

### Gerçek donanım doğrulaması (23.12.2026)

İlk denemede soğuk MiMo yüklemesi 8.543 ms sürdü. Sonraki model çağrıları bellekteki MiMo'yu tekrar kullandı; ölçülen yükleme süresi 1–2 ms oldu. İlk planda MiMo uzman rolünde yanlış plan eylemi seçti ve doğrulama bunu engelledi; 180 saniyelik test sınırında görev durduruldu. Bu gözlemden sonra uzmanlar için rol bazlı JSON şeması ve ayrı rol talimatları eklendi, destekleyen modellerde uzman düşünme modu kapatıldı.

Düzeltme sonrası gerçek bir plan `Supervisor → Coder → Reviewer → Supervisor` sırasıyla dört çağrıda tamamlandı. Tüm çağrılar ilk denemede geçerli çıktı üretti. 3.088 giriş, 453 çıkış tokenı kaydedildi. Ollama'nın bildirdiği model yükleme süresi dört çağrıda sırasıyla 1, 1, 1 ve 2 ms, toplam model işlem süresi yaklaşık 82 saniye oldu. Bu küçük test modelin işlem doğruluğunu genel olarak garanti etmez; plan akışını, role özgü kararları, sıcak model tekrar kullanımını ve veri kaydını doğrular. İlk ve ikinci test görevleri panelde geçmiş içinde bırakıldı.

Panelin Orchestrator ve Ollama profil formlarında geçici ayar değişikliği kaydedilip önceki değerlerine döndürüldü. Gerçek sistemd ayarları okunarak kontrol edildi; yönetici onayı gerektiren global servis değişikliği yapılmadı. Sistemde `polkitd`, `pkexec` ve aktif GNOME oturumu mevcut. Servis uygulaması kullanıcının yönetici kimlik doğrulamasıyla tamamlanır.
