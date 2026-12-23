# LocalAgentOS — yerel çok ajanlı sistem

Bu klasör, farklı yerel modelleri aynı iş üzerinde sırayla görevlendirecek Python tabanlı bir sistemin geliştirme ortamıdır. Kurulumda hiçbir yapay zekâ modeli indirilmez. Mevcut `mimo-v2.6:9b` modelinin Ollama'daki kaydı kullanılır.

## Mimari

```mermaid
flowchart TD
    U[Kullanıcı hedefi] --> O[Python orchestrator]
    O --> S[Supervisor]
    S --> O
    O --> R[Researcher]
    O --> C[Coder]
    O --> T[Tester]
    O --> V[Reviewer]
    R --> O
    C --> O
    T --> O
    V --> O
    O <--> D[(SQLite / görev geçmişi)]
    O <--> W[Git çalışma alanları]
    O --> L[Ollama / tek aktif model]
```

Altyapı, Python worker, kalıcı görev döngüsü, ajan izinleri ve web paneli hazırdır. Yönetim paneli bölümünde mevcut kapsam ve kullanım ayrıntıları bulunur. `config/environment.yaml` yürütme sınırlarını tanımlar.

## Mevcut bilgisayar

- NVIDIA GeForce RTX 3050 Laptop GPU, 6 GB VRAM, sürücü 580.196.07.
- Yaklaşık 16 GB RAM, kurulum başlangıcında 265 GB boş disk alanı.
- Python 3.12.3, Node 26.14.0, Ollama 0.40.25, OpenCode 2.6.7, Git 2.43.0, Docker 29.10.2 ve Compose 5.8.1.
- Ollama sistem servisinde `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, flash attention ve `q8_0` KV cache etkin. Mevcut servis yapılandırması 32768 context kullanıyor. Proje yapılandırmasında 8192 context seçildi. Daha kısa context, 6 GB VRAM için başlangıçta daha düşük bellek tüketimi sağlar. Gerçek performans gelecekte ölçülmelidir.
- API çağrılarında varsayılan `keep_alive: 300` saniye kullanılır; aynı model ardışık ajan görevlerinde bellekte kalır. Model boyutu tek başına VRAM kullanımını belirlemez, KV cache ve çalışma tamponları da yer kaplar. MiMo'nun 6.6 GB model dosyası tamamen 6 GB GPU belleğine sığmayabilir.

## Kullanılacak araçlar

| Bileşen | Amacı | Konumu |
|---|---|---|
| Python sanal ortamı | Orchestrator geliştirme, HTTP, Pydantic, YAML | `.venv/` |
| SQLite | Kalıcı görev ve olay verileri | `database/agents.db` |
| OpenCode | Kodlama ajanının ileride kullanacağı CLI | `scripts/opencode-local` |
| Context7 | MCP üzerinden teknik dokümantasyon erişimi | `integrations/context7/` |
| SearXNG | İnternet araştırması, JSON API | `compose.yaml` |
| DDGS | Alternatif web arama istemcisi | `.venv/` |
| Playwright | Chromium ile web uygulaması testleri | `browsers/` |
| Git / Docker | Proje geçmişi ve izole test | `workspaces/`, `scripts/sandbox-run` |
| FastAPI / Uvicorn | Daha sonra API geliştirmek | `.venv/` |
| React / Vite | Daha sonra geliştirilecek yönetim paneli | `dashboard/` |

Ollama, Node, Docker, Git ve OpenCode bilgisayarda bulunan sistem araçlarıdır. Projeye özel Python/Node paketleri, yapılandırmalar, tarayıcı, veriler ve önbellek bu klasördedir. Docker imajlarını Docker kendi imaj deposunda saklar. Mevcut Ollama model deposu da sistem servisinin mevcut konumundadır.

## İlk kurulum (Ubuntu)

```bash
git clone https://github.com/Mehmetdora/LocalAgentOS.git
cd LocalAgentOS
scripts/setup-local
cp -n config/access.example.yaml config/access.yaml
scripts/install-desktop-app
```

Python 3, Node.js/npm, Git, Docker Compose ve Ollama sistem araçları önceden kurulu olmalıdır. Model atamalarını `config/models.yaml` üzerinden kendi kurduğun modellerle düzenle. Erişim izinlerini panelden seç. Model dosyaları bu depoya dahil değildir.

## Kullanım

Terminalde:

```bash
cd /path/to/LocalAgentOS
source scripts/env.sh
scripts/doctor --browser
```

`doctor` model çalıştırmadan sistem bileşenlerini ve yerel API erişimini denetler. Paketleri tekrar kurmak gerekirse `scripts/setup-local` komutunu kullan. Python ve npm sürümleri lock dosyalarındadır. `scripts/init-db.py` boş veritabanını hazırlamak için tekrar çalıştırılabilir.

Arama motorunu gerektiğinde aç ve kapat:

```bash
docker compose up -d searxng
scripts/search "Python SQLite WAL documentation"
docker compose stop searxng
```

Context7 yerel MCP sunucusu `scripts/context7` ile stdio üzerinden başlatılabilir. MCP istemcisinden bu komutu tanımlayarak kullanılabilir. Context7 ve web aramaları dış servislere sorgu gönderir. Context7 kotası gerekiyorsa `CONTEXT7_API_KEY` ortam değişkeni kullanılabilir.

OpenCode CLI:

```bash
scripts/opencode-local --version
scripts/opencode-local run --help
```

Wrapper, OpenCode'un yapılandırma ve önbelleğini `runtime/opencode/` içinde yönetir. OpenCode'u bağımsız bir oturumda kullanmak için CLI'ın `--standalone` seçeneği vardır. Otomatik kod ajanı entegrasyonunda çalışma alanı ve izin sınırlarının uygulanması sonraki geliştirme işidir.

Docker ile manuel izole komut örneği (önce uygun imajı edin):

```bash
mkdir -p workspaces/demo
scripts/sandbox-run demo python:3.12-slim python --version
```

Sandbox komutu yalnızca seçilen workspace'i bağlar, ağı kapatır, kaynakları sınırlar ve root yetkisi vermez. `--pull=never` kullandığı için gerekli imaj önce Docker ile edinilmelidir.

## Model atamaları

`config/models.yaml` içinde beş rol başlangıçta mevcut MiMo modeline işaret eder. İleride her rolü bağımsız değiştirebilirsin. Qwen2.5-Coder 7B/3B ve Qwen3 4B adayları henüz indirilmedi ve bu bilgisayarda benchmark yapılmadı. Modellerin gerçek etiketleri ve araç çağırma/JSON uyumluluğu indirme aşamasında doğrulanmalıdır.

## Sonraki geliştirme sırası

1. Python model yöneticisi, Pydantic görev ve sonuç sözleşmeleri; mevcut MiMo ile structured output testi.
2. Supervisor → worker → supervisor döngüsü, SQLite checkpoint ve sınırlı tekrar denemeleri.
3. OpenCode, MCP, SearXNG ve Playwright araçlarının görev akışına bağlanması; izole workspace ve Git.
4. Uzman modelleri ekleyip aynı görevleri karşılaştırarak ölçme. Gerekirse context, quantization ve atama ayarlarını değiştirme.
5. Arka plan worker'ı (systemd user servisi) ve süre sınırı; sistem uyku ayarlarını kullanıcıyla belirleme.
6. FastAPI ve React yönetim paneli.

İlk üç adım için ağır ajan framework'ü gerekmiyor. Python durum makinesi, doğrulanmış JSON ve SQLite bu donanımda anlaşılır bir başlangıç sağlar. LangGraph gibi bir framework gerekirse sonradan eklenebilir.

## Kaynaklar

- [Ollama model belleği ve paralellik](https://docs.ollama.com/faq)
- [Ollama yapılandırılmış API çıktısı](https://docs.ollama.com/api/generate)
- [OpenCode yerel model seçimi](https://opencode.ai/docs/models)
- [OpenCode yetkileri](https://opencode.ai/docs/permissions)
- [Context7 yerel MCP kurulumu](https://github.com/upstash/context7/blob/master/docs/resources/developer.mdx)
- [SearXNG Docker kurulumu](https://docs.searxng.org/admin/installation-docker)
- [SearXNG JSON API](https://docs.searxng.org/dev/search_api)
- [Playwright tarayıcı kurulumu](https://playwright.dev/python/docs/browsers)

## İlk kurulum doğrulaması (23.12.2026)

- Python `pip check` başarılı; SQLite bütünlük testi `ok`.
- Ollama API, GPU ve Docker daemon erişimi doğrulandı. Ollama'da yalnızca mevcut `mimo-v2.6:9b` var, aktif model bulunmuyor.
- Context7 MCP initialize ve list_tools başarılı (`resolve-library-id`, `query-docs`). Dış doküman sorgusu henüz yapılmadı.
- SearXNG HTTP 200; Python SQLite dokümantasyonu sorgusunda 10 JSON sonucu geldi. Bir arama motoru zaman aşımına uğradı. Test sonrasında konteyner durduruldu.
- Chromium gerçek headless tarayıcı açılışı ve yerel HTML testi başarılı.
- Docker Python 3.12 test konteynerinde UID 1000, çalışma alanı `/workspace` doğrulandı.
- React sunucu tarafı örnek render ve Vite paket yükleme testi başarılı.
- Yeni yerel geliştirme ortamı, tarayıcı ve önbellekler yaklaşık 1.35 GB disk kullanıyor. Docker imajları ayrıca Docker deposundadır.
- OpenCode bağımsız oturumda yerel `ollama/mimo-v2.6:9b` modelini listeliyor. Model çıkarımı başlatılmadı.

## Yönetim paneli

Paneli tarayıcıdan [http://127.0.0.1:8765](http://127.0.0.1:8765) adresinde kullanabilirsin. FastAPI hem API'yi hem de derlenmiş React arayüzünü sunar. Panel sadece yerel bilgisayarda dinlemektedir.

```bash
cd /path/to/LocalAgentOS
scripts/dashboard-control start    # kullanıcı systemd servisi, arka planda worker
scripts/dashboard-control status
scripts/dashboard-control stop     # görev kuyruğu SQLite'da kalır
scripts/dashboard-control logs     # servis günlükleri
```

Ön planda geliştirme veya hata ayıklama için `scripts/dashboard-start` kullanılır. Önce arka plan servisini durdur. Arayüz değişikliklerinden sonra `npm run build --prefix dashboard` ve `scripts/dashboard-control restart` çalıştır.

Panelde:

- **Görevler:** yeni prompt, isteğe bağlı başlangıç zamanı, kalıcı geçmiş, ajan adımları, duraklatma, devam, durdurma, yeniden çalıştırma, sonuç ve dosya önizleme/indirme, JSON dışa aktarma.
- **Canlı sistem:** işlemci, RAM, GPU, VRAM, GPU sıcaklığı ve disk durumu; görev sırasında üç saniyede bir kayıt. Modelin gerçek Ollama token istatistikleri, süre, yükleme zamanı ve üretim hızı.
- **Modeller:** yerel model envanteri, aktif model, quantization, model manifest ve blob yolları, model ayrıntıları ve bellekten çıkarma. Panel otomatik model indirmez.
- **Ajanlar ve ayarlar:** beş rol için model ataması, context, üretim, zaman aşımı, deneme ve adım sınırları. Ayarlar yeni görevler için snapshot alınır.
- **İşlem kayıtları:** SQL olay geçmişindeki model mesajları ve yanıtları, ajan devirleri, çalışma alanı dosyaları, terminal komut/çıktıları, arama HTTP isteği ve cevapları.
- **Onay merkezi:** ajan terminal veya arama aracı çağırmak istediğinde bir kez onay veya ret verilir. Terminal yalnızca belirlenen görev workspace'ini bağlayan Docker Python ortamında ve kapalı ağla çalışır.
- **Sistem:** SearXNG başlatma/durdurma, yerel servis ve araç durumları.

Worker supervisor planlarını ve uzman iş paketlerini sıralı yürütür, JSON çıktıları doğrular, araç sonuçlarını kaydeder ve yalnızca gerektiğinde sınırlı düzeltme planı ister. İşlem yeniden başlatıldığında tamamlanmış adımlar kalır ve yarım kalan ajan isteği yeniden başlatılır. Kesintiye uğramış bir komut otomatik olarak tekrar yürütülmez. Duraklatma bir sonraki güvenli adım sınırında devreye girer; durdurma çalışan model isteğini iptal eder ve Docker komutunu sonlandırır. Zamanlanmış görevler worker çalışırken tetiklenir; kullanıcı oturumu kapalı veya bilgisayar uykudayken çalışmak için ayrıca güç/oturum servisi ayarları gerekir.

İlk sürümde ajanların aracı doğrudan Python worker üzerinden yapılandırılmış çıktılarla çalışır. OpenCode, Context7 ve Playwright kurulu ve ayrı olarak kullanılabilir; bu üç aracın çağrılarını aynı ajan döngüsüne bağlama henüz tamamlanmadı. Ağ kayıtları, worker'ın SearXNG'ye gönderdiği istek ve dönen kaynakları kapsar. SearXNG'nin içindeki arama motorlarının tüm ağ trafiğini paket düzeyinde izlemez.

Doğrulama: `python -m pytest -q tests/test_control_plane.py` (sanal ortam içinde). 23.12.2026'da gerçek MiMo ile panel doğrulama görevi tamamlandı; 366 giriş ve 42 çıkış tokenı, yedi sistem ölçümü kaydedildi.

## Orchestrator ve Ollama gelişmiş ayarlar

Ayrıntılı mimari, araştırma kaynakları, koruma kuralları ve ayarlanabilir değişkenler: [docs/orchestration.md](docs/orchestration.md). Panelde Orchestrator ve Ollama ayarları ayrı sayfalardır.

## System Operator ve erişim modları

Erişim ve araçlar sayfasından Host Assistant/Project Mode dizinlerini, işlem izinlerini ve ön izinleri yönet. Basit klasör, dosya, sistem ve aritmetik istekleri Direct Action olarak Python üzerinden yürür. Karmaşık görevler planlı ajan işleyişini kullanır. [Mimari, güvenlik sınırları ve karşılaştırmalı test sonuçları](docs/execution-modes.md).

## Ubuntu masaüstü uygulaması

**Local AI** Ubuntu uygulama menüsünden açılabilir. Mevcut React paneli ayrı bir Chrome/Chromium uygulama penceresinde açılır; adres çubuğu ve tarayıcı sekmeleri bulunmaz. Uygulama simgesi ve GNOME pencere sınıfı `local-ai` olarak tanımlanmıştır. Ayrı tarayıcı profili `runtime/desktop-profile/` içinde saklanır.

- Menüden **Local AI** uygulamasını çalıştır veya `scripts/desktop-launch` komutunu kullan.
- Başlatıcı Ollama, Python worker ve FastAPI servisini gerektiğinde otomatik başlatır. SearXNG yalnızca gerektiğinde kullanılır.
- Son Local AI penceresi kapandığında worker, SearXNG konteyneri ve Ollama sistem servisi durdurulur. Ollama otomatik boot başlangıcı devre dışı bırakılır. İşlemler için gerekiyorsa Ubuntu yönetici kimlik doğrulama penceresi açılır. SQLite kayıtları korunur, yarıda kalan işler bir sonraki açılışta işlenebilir. Docker sistem daemona müdahale edilmez.
- Menü kaydını yeniden kurmak için `scripts/install-desktop-app` kullan. Kullanıcıya ait `~/.local/share/applications/local-ai.desktop` dosyası oluşturulur.
- Worker'ı bilinçli olarak durdurmak için `scripts/dashboard-control stop` kullan.

Kurulum sırasında bilgisayardaki mevcut Google Chrome kullanılır. Gerekirse yerel Chromium kurulumuna geçilir. Yeni bir AI modeli veya Electron çalışma motoru indirilmez. Bu uygulama günlük tarayıcı profilinden ayrı bir uygulama penceresi kullanır.
