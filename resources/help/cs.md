# Nápověda DiskManager

## Rychlý start

- DiskManager se spouští se systémem a sídlí v oznamovací oblasti (vedle hodin).
- Hlídá disky sám: dotazuje se jich každých 5 minut a upozorní, když něco není v pořádku.
- Kliknutím na ikonu v oznamovací oblasti zobrazíte stav nebo otevřete okno programu.
- Chcete-li disk zkontrolovat hned, stiskněte na jeho kartě **Kompletní kontrola**.

## Co znamenají barvy

Ikona ukazuje nejhorší stav ze všech disků:

- **Zelená** — všechny disky jsou v pořádku. Na kartě: **Vše v pořádku**.
- **Žlutá** — je tu varování: otevřete program a přečtěte si důvod. Na kartě: **Vyžaduje pozornost**.
- **Červená** — vážný problém: co nejdříve zkopírujte důležité soubory. Na kartě: **Disk může selhat**.
- **Černá** — disk neodpovídá nebo spojení vypadává: nejprve zkontrolujte kabel a napájení. Na kartě: **Problém řadiče nebo kabelu**.
- **Šedá** — zatím nejsou údaje: disk byl právě připojen nebo o sobě nic nehlásí (například přes některé USB adaptéry). Na kartě: **Žádná data**.

## Nabídka ikony v oznamovací oblasti

Klikněte na ikonu v oznamovací oblasti pravým tlačítkem myši, otevře se nabídka:

![Nabídka ikony v oznamovací oblasti](images/cs/tray_menu.png)

- **Stav** — všechny disky s barevnými tečkami (barvy jsou popsány výše), modelem a sériovým číslem. Každý disk má vlastní podnabídku: kontrola připojení, diagnostika a kopírování dat právě tohoto disku.
- **Režim: Auto** — ukazuje aktuální režim operací; kliknutím se přepíná mezi automatickým a ručním.
- **Odvolat všechna povolení AI** — okamžitě zruší vše, co jste AI povolili. Položka ukazuje počet platných oprávnění; pokud žádná nejsou, je neaktivní.
- **Otevřít program** — otevře okno programu.
- **Ukončit** — úplně ukončí program; sledování disků se zastaví.

Ostatní položky otevírají stejnojmenné sekce programu.

Takto vypadá seznam disků v položce **Stav**:

![Nabídka ikony v oznamovací oblasti](images/cs/tray_status.png)

## Části programu

- **Přehled** — karta každého disku: verdikt jednoduchými slovy, důvod a tlačítko se správnou akcí. **Podrobnosti** otevře hodnoty SMART, grafy a prognózu. Jsou tam vidět i připojené oddíly: název, souborový systém, obsazené a volné místo.
- **Historie kontrol** — všechny kontroly a akce u všech disků, s filtry. Zprávu z každé kontroly lze otevřít, zkopírovat nebo uložit.
- **Diagnostika** — jednotlivé kontroly: autotest, povrch, protokol chyb, kabel a port, odhalení falešné flešky.
- **Údržba** — uvolnění nepoužitého místa SSD (TRIM), úspora energie a hluk, oprava sektorů, firmware, restart zamrzlého disku. Tlačítko **Vymazat disk…** před prodejem zaplní disk nulami: data už nepůjde vrátit.
- **Obnova dat** — kopie selhávajícího disku, hledání smazaných souborů, obnova oddílů, kontrola souborového systému.
- **Test rychlosti** — rychlost čtení a zápisu ve srovnání s normou pro daný typ disku. **Rychlý graf rychlosti…** ukáže asi za minutu rychlost po celém disku a nic nezapisuje.
- **Nastavení** — jazyk, vzhled, velikost písma, spouštění, četnost kontrol, přístup AI, součásti.

## Kompletní kontrola

Tlačítko **Kompletní kontrola** na kartě disku otevře kompletní kontrolu. Probíhá po krocích: stav SMART, protokol chyb disku, systémový protokol, rychlost odezvy, krátký autotest a prognóza. Dlouhé kroky se vybírají zvlášť: čtení celého povrchu, dlouhý autotest, test rychlosti, kontrola flešky.

- Kontrolu lze pozastavit, zastavit a dokončit později, i po restartu programu.
- Jeden krok lze spustit samostatně tlačítkem **Jen tento**.
- Během kontroly počítač sám neusne.
- Na konci uvidíte výsledek: **Disk je v pořádku**, **Jsou připomínky**, **Zkopírujte důležitá data** nebo **Kontrola nedokončena**.
- **Uložit zprávu** uloží výsledek do souboru a záznam zůstane v části **Historie kontrol**.
- Rychlost, odezva a IOPS ve zprávě pocházejí z jednoho testu, jehož název je uveden vedle. **SEQ1M** jsou velké bloky za sebou, **RND4K** malé bloky na náhodných místech, což je vždy mnohem pomalejší.

## Kdy program varuje

Upozornění přijde v těchto případech:

- **Celkový stav se změnil na žlutý nebo červený.** Upozornění přijde v okamžiku změny. Dokud se barva nezmění, program ho neopakuje, ani když se připomínka objeví u dalšího disku. Úplný obraz vždy ukazuje **Přehled**.
- **Disk přestal odpovídat.** Program našel v systémovém protokolu chyby spojení s diskem nebo se nedočkal odpovědi. Ikona zčerná a otevře se okno programu.
- **Rychle roste mechanické opotřebení.** Pevný disk zaparkoval hlavy nebo se zastavil více než 15krát za 24 hodin. Opakuje se nejvýše jednou za 6 hodin. Obvykle pomůže šetrnější režim v bloku **Úspora energie a hluk**.
- **AI žádá o povolení** k testu nebo opravě (viz část o asistentech AI).

Aby upozornění neobtěžovala, stejné varování o disku přijde nejvýše jednou za 5 minut a kritické nejvýše jednou za minutu.

**Jak to nastavit.** Varování o stavu disků zapíná položka **Upozornit, když má disk problém** v části **Nastavení**. Upozornění na chyby řadiče a způsob doručení najdete tamtéž pod tlačítkem **Pro odborníky…**.

## Jak se počítají chyby

Disk si vede vlastní počítadla chyb. Většina se sčítá po celý život disku a nikdy se nevynuluje, takže staré chyby samy o sobě nejsou důvodem k obavám.

**Hlavní pravidlo: varuje růst, ne samotné číslo.** Program si pamatuje hodnotu počítadla podle sériového čísla disku. Pokud vzrostla, varování trvá 7 dní od posledního růstu. Pokud se počítadlo 7 dní nehne (například jste vyměnili kabel), varování zmizí samo.

- Při prvním setkání s diskem se aktuální číslo bere jako výchozí bod.
- Není-li sériové číslo známé, růst nelze ověřit a každé číslo větší než nula se považuje za problém.
- Nestabilní sektory jsou výjimka: nejde o nahromaděnou historii, ale o problém právě teď, proto varují vždy.
- Výjimkou je i poškození samotného disku (nahrazené a neopravitelné sektory, chyby média): dokud program neověří, že číslo neroste, je stav žlutý. Pokud číslo neroste, je stav zelený a od 50 se zobrazí poznámka o starém poškození. Chyby média NVMe dávají žlutý stav při jakémkoli počtu.

| Hodnota | Žlutá | Červená |
|---|---|---|
| Teplota disku SATA | od 45 °C | od 65 °C |
| Teplota NVMe | od 70 °C | od 80 °C |
| Nahrazené sektory, SATA (rostou) | od 1 | od 50 |
| Nestabilní sektory | — | od 1 |
| Neopravitelné chyby čtení (rostou) | — | od 1 |
| Chyby přenosu uvnitř disku, End-to-End (rostou) | — | od 1 |
| Disk neodpověděl včas (roste) | od 1 | od 10 |
| Chyby kabelu, CRC (rostou) | od 1 | nikdy |
| Opotřebení NVMe | od 85 % | od 98 % |
| Opotřebení ostatních SSD | od 80 % | od 95 % |
| Záložní paměť NVMe | blízko meze | na mezi nebo pod ní |
| Chyby integrity NVMe (rostou) | od 1 | — |
| Záznam v protokolu chyb disku | za posledních 24 hodin provozu | — |
| Autotest nebo celkové hodnocení SMART | — | neprošly |

Chyby kabelu nikdy nezmění disk na červený: téměř vždy je na vině kabel nebo konektor, ne samotný disk.

## Jak vzniká prognóza

Prognóza ukazuje riziko selhání, očekávanou dobu a jistotu odhadu. Počítají ji pravidla programu, ne AI.

- Každý problém přidá body: hodnota pod mezí výrobce 20, rostoucí kritické počítadlo 15, méně důležité 5. Započítává se i teplota, opotřebení a doba provozu.
- Součet bodů určí úroveň: **Nízké** — méně než 15, **Střední** — od 15, **Vysoké** — od 40, **Kritické** — od 70.
- Seznam **Citlivost** pod tlačítkem **Pro odborníky…** mění přísnost: při vysoké jsou meze o 10 bodů nižší, při nízké o 10 vyšší.
- Je to pravděpodobnost, ne záruka. Disk může selhat i bez varování, proto zálohu potřebujete vždy.

## Co dělat, když disk může selhat

1. **Zkopírujte důležité soubory** na jiný disk nebo do cloudu. To je nejdůležitější.
2. Pokud disk zamrzá, cvaká nebo mizí, otevřete **Obnova dat** → **Zkopírovat celý disk**: kopírování začne zdravými oblastmi.
3. **Disk neformátujte ani neopravujte**, dokud data nejsou zkopírovaná: urychluje to selhání.
4. Nerestartujte počítač bez potřeby: disk se už nemusí rozběhnout.
5. Pokud si nejste jisti, stiskněte v této části **Nahlásit problém** a pošlete soubor odborníkovi.

## Čím se liší HDD a SSD

- **HDD** — pevný disk s otáčejícími se plotnami. Pomalejší, hlučný, bojí se nárazů, mechanicky se opotřebovává. Levnější při stejné kapacitě.
- **SSD** — paměť bez pohyblivých částí. Rychlejší, tichý, nevadí mu otřesy, ale má omezený počet zápisů.
- **NVMe** — nejrychlejší druh SSD, připojený přímo k základní desce.

Program vybírá kontroly podle typu disku: u HDD je důležitější stav povrchu, u SSD zbývající životnost.

## Proč přes USB chybí část údajů

Mnoho USB adaptérů **nepropouští** údaje vlastní diagnostiky disku a program je nemůže získat.

- Není to závada: disk může být zcela zdravý.
- V seznamu bývá takový disk šedý.
- Zkuste jiný adaptér nebo port a pro přesnou kontrolu připojte disk uvnitř počítače.
- Kopírování souborů a kontrola povrchu přes USB obvykle fungují.

## Flash disky a paměťové karty

Flash disky nehlásí svůj zdravotní stav. To není závada.

- Místo hodnocení je na kartě **Bez vlastní diagnostiky**; vidíte také název, jmenovku, souborový systém a místo.
- V **Podrobnostech** není teplota, provozní hodiny, prognóza ani hodnoty SMART: flash disk je nemá.
- **Kompletní kontrola** otevře kontrolu. **Kontrola flash paměti** ukáže, zda skutečná kapacita odpovídá udávané.
- Systém může upozornit, že na flash disku dochází místo. To je normální: testovací soubory se po kontrole smažou.
- Test rychlosti u flash disků funguje.
- V **Kompletní kontrole** test rychlosti flash disk nebo kartu pouze čte: nic nezapisuje a funguje, i když karta není otevřená ve správci souborů. Rychlost zápisu měří část **Test rychlosti**.
- Karta **Žádná data** znamená, že disk je připojen, ale nepodařilo se ho přečíst: zobrazí se model a velikost.
- **Vymazat disk…** v části Údržba zaplní flash disk nebo paměťovou kartu nulami. Karta nemá sériové číslo — průvodce místo něj chce zadat název disku (např. sdg) ze seznamu vlevo.
- Pokud jste kartu vyjmuli nebo vyměnili, otevřete průvodce znovu: před zápisem program ověří, že na místě je stále stejné médium, a při výměně odmítne.
- Tlačítko **Zkontrolovat čtečku a kartu** v „Podrobnostech“ zjistí, co je špatně: čtečka, kontakt nebo samotné médium. Kontrola data pouze čte a vyžaduje heslo.
- Odpovědi testu: „čtečka neodpovídá“ — zkontrolujte čtečku, kabel a port; „žádná karta nebo kontakt“ — zasuňte kartu až na doraz; „neinicializuje se“ — znovu vložte kartu nebo použijte jinou čtečku; „není rozpoznána“ — karta nehlásí svou kapacitu; „médium nelze číst“ — neformátujte jej, obnovte data; „zkontrolovaná místa jdou přečíst“ — rychlá kontrola prošla, celou kartu ale projde jen „Kompletní kontrola“. Průběh a výsledek každého kroku jsou vidět v podrobnostech.
- Je-li vinna sama čtečka, test to řekne přímo a ukáže její odpovědi. „Odpoví s nesprávným číslem“ je chyba čtečky, ne karty: tlačítko **Obejít chybu čtečky** zapne čtení navzdory chybě. Čtečka se na několik sekund odpojí a vrátí; do restartu jsou karty v ní jen pro čtení. „Při čtení zmlkne“ — změňte port nebo čtečku. „Přečetlo se jinak“ — kopírujte přes **Zachránit soubory**.
- Program pozná kartu podle značky jejího souborového systému. Pokud na ní byly dříve nalezeny chyby, při připojení se objeví oznámení a řádek na kartě; nová čistá kontrola varování zruší, ale záznam o chybě zůstane v historii. Formátování značku změní — kartu nemusí poznat; kopie vytvořená obrazem má stejnou značku.
- Karta také ukazuje «Tato karta ještě nebyla zkontrolována» u nové karty a varuje «Karta nebo čtečka selhávají» při chybách čtení nebo častých resetech USB portu v systémovém protokolu.
- V **Podrobnostech** karty blok **Čtečka karet** zobrazuje model čtečky a její sloty — ve kterém je karta a který je prázdný.
- Tlačítko **Zachránit soubory** na kartě a v **Podrobnostech** kopíruje soubory z vadné karty: připojí se pouze pro čtení, každý soubor se čte dvakrát a porovnává. Když čtečka zamrzne — pauza, vytáhněte ji a znovu zasuňte; pokračování na jiné kartě se odmítne. „Poškozený“ znamená, že se soubor přečetl, ale čtení se lišila; nečitelné se nevrátí — pro to se vytvoří obraz.
- Tlačítko **Vytvořit obraz** uloží celou paměťovou kartu do jednoho souboru na jiném disku: vyberte disk v seznamu, nic se z něj nesmaže. Jinou složku zvolíte tlačítkem **Soubor obrazu…**. Je-li karta v systému otevřená, program nabídne její odpojení. Připojené čtečky, i prázdné, jsou uvedeny dole v přehledu.
- Pokud se nezachránilo vše, klikněte ve zprávě na **Zopakovat v šetrném režimu**. Má tři volby: malé bloky (čtečka zamrzá), více opakování (čtení se rozešla) a ponechání čitelné části (soubor nelze přečíst). Opakují se jen poškozené a nezachráněné soubory.
- Tlačítko **Získat soubory z obrazu** ve zprávě o záchraně vytahuje soubory z již pořízeného obrazu: nejdřív podle záznamů souborového systému — tak se vrátí názvy a složky, zaškrtnutí přidá i smazané — a co souborový systém zapomněl, najde PhotoRec podle obsahu. Metoda „podle obsahu“ nezná ani názvy, ani složky: takové soubory přijdou jako f0001.jpg. Dokud data nejsou zachráněná, kartu nepoužívejte a neformátujte — nové snímky přepíšou smazané. „Poškozený“ — soubor se nedočetl celý nebo dekodér našel poškození; takové soubory se nemažou.


## Zálohování podle plánu

DiskManager **nedělá** zálohy podle plánu. K tomu slouží osvědčené programy:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — jednoduché automatické kopírování vašich souborů.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — snímky systému pro návrat po nepovedené aktualizaci.

Část **Obnova dat** je pro jiný případ: zachraňuje data z disku, který už selhává. Pečlivě zkontrolujte, který disk je vybrán jako cíl: vše na něm bude smazáno.

## Nahlášení problému

1. Stiskněte v této části **Nahlásit problém** a zvolte, kam uložit archiv ZIP.
2. Přiložte archiv k hlášení problému na [GitHubu](https://github.com/solvikit/diskmanager/issues).
3. Obsahuje jen technické informace: stav disku, historii kontrol, prognózu a údaje o systému. **Osobní soubory v něm nejsou**, sériové číslo je skryté, ale je tam model disku.

Je-li disků více, archiv se týká vybraného disku, a pokud není vybrán žádný, prvního v seznamu.

## Jednoduchý a expertní režim

- **Jednoduchý** — doporučený všem: srozumitelné texty a jen bezpečné akce.
- **Expertní** — technické podrobnosti a nebezpečné operace.

**Jak ho zapnout:** **Nastavení** → **Pro odborníky…** → **Pokročilé** → **Expertní režim** → **Zapnout**. Je třeba napsat větu `I KNOW WHAT I AM DOING`. Stejné tlačítko ho vypne bez potvrzení.

**Co přibude:** karty **Závislosti a znalostní báze** a **Server MCP**, oprava souborového systému, hardwarový reset disku a technické popisy kontrol.

Samostatně funguje přepínač režimu operací v nabídce ikony: v režimu **Auto** program jen sleduje, nebezpečné akce jsou dostupné pouze v režimu **Ruční**.

## Nastavení a součásti

- **Jazyk a velikost písma.** Nový jazyk začne platit po restartu programu.
- **Četnost kontrol.** Od jednou za minutu po jednou za hodinu; obvykle stačí 5 minut.
- **Upozornění e-mailem…** Program pošle e-mail, když disk začne selhávat. E-maily se posílají, jen když program běží.
- **Součásti.** Dole v části vidíte, které programy chybí a k čemu slouží. Nainstalujete je tlačítkem **Nainstalovat**.
- Nastavení je v `~/.config/diskmanager/config.ini`, historie v `~/.local/share/diskmanager/`.

## Asistenti AI: připojení přes MCP

Program lze připojit k asistentovi AI, který podporuje protokol MCP (například Claude, Cursor nebo Windsurf). Bude moci číst údaje o discích, vysvětlovat je jednoduchými slovy a s vaším povolením spouštět kontroly. Ve výchozím stavu je přístup vypnutý.

**Jak ho připojit:**

1. V programu otevřete **Nastavení** → **Přístup AI** a zapněte **Povolit asistentům AI používat program**.
2. Přidejte server do nastavení MCP svého asistenta AI:

```
{
  "mcpServers": {
    "diskmanager": {
      "command": "/opt/diskmanager/bin/diskmanager-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

3. Pro Claude Code stačí jeden příkaz: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Restartujte asistenta AI a zeptejte se: „Jaké disky jsou připojené?“

**Co může AI číst:** seznam disků, hodnoty SMART, prognózu, historii kontrol, protokol chyb disku a vývoj kterékoli hodnoty v čase.

**Důležité pro soukromí.** Program sám neposílá údaje o discích na internet. Asistent AI ale dostává modely, sériová čísla a hodnoty disků, a pokud běží v cloudu, dostanou se tyto údaje k jeho provozovateli. Pokud vám to nevyhovuje, použijte místní AI (část o Ollama).

## Analýza a prognóza s pomocí AI

Když je asistent připojený, ptejte se běžnými slovy. Příklady:

- „Zkontroluj stav všech disků a řekni, který vyměnit jako první.“
- „Ukaž, jak se měnily nahrazené sektory na /dev/sda, a vysvětli, zda růst zrychluje.“
- „Porovnej poslední kontrolu povrchu s předchozí.“
- „Přečti protokol chyb disku: je problém v disku, nebo v kabelu?“
- „Sestav prognózu na půl roku podle opotřebení SSD a teploty.“
- „Sestav plán: co zkontrolovat dnes a co za měsíc.“

**Jak získat užitečnou odpověď:**

- Nechte program běžet alespoň několik dní: trendy vznikají z nasbírané historie.
- Žádejte AI, aby uvedla hodnoty a data, o která se závěr opírá, a porovnejte je s programem.
- Prognóza AI je názor. Hodnocení programu nemění a rozhodnutí o výměně disku je na vás.

**Testy a opravy na žádost AI.** Tři položky v bloku **Přístup AI** dovolují AI žádat o akce. Všechny jsou ve výchozím stavu vypnuté:

- **Testy bez zápisu: autotest, kontrola povrchu** — data se nemění.
- **Oprava souborového systému a test badblocks** — zapisuje na disk, proto nejprve udělejte kopii.
- **Nebezpečné akce: přepis sektorů a reset disku** — část dat může být ztracena.

**Jak to probíhá:**

1. AI požádá a objeví se okno: který disk, co chce udělat, na jak dlouho a proč.
2. **Povolit…** se zeptá na heslo, **Změnit rozsah** umožní odebrat přebytečné. Zavřít okno znamená odmítnout.
3. Nebezpečné akce vyžadují zvláštní zaškrtnutí a odpověď, zda existuje kopie dat.
4. Po uplynutí doby AI nezačne nic nového, ale rozdělanou práci dokončí. **Odvolat všechna povolení AI** zastaví i ji.

Na systémovém disku smí AI spustit jen autotest. Formátování, mazání a kopírování disků není pro AI dostupné nikdy.

## Místní AI (Ollama)

Experimentální funkce: model ve vašem počítači vysvětluje prognózu jednoduchými slovy. Data neodcházejí do sítě. **Riziko vždy hodnotí pravidla programu**, text AI na něj nemá vliv.

1. Nainstalujte Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Stáhněte model, například: `ollama pull qwen2.5:3b`
3. Otevřete **Nastavení** → **Pro odborníky…** a zapněte **Zapnout vrstvu LLM (vysvětlení a doporučení)**.
4. Stiskněte **Zkontrolovat připojení** a podle potřeby vyberte model.

- **Režimy:** **Jen vysvětlení** nebo **Vysvětlení + doporučení** (rady jsou označeny zvlášť).
- **Kde je to vidět:** v bloku **Vysvětlení AI (experimentální)** v prognóze a v řádku zprávy z kompletní kontroly.
- Model dostává jen technická fakta: typ disku, teplotu, nalezené problémy. Sériové číslo a cesty k souborům se nepředávají.
- Je-li Ollama vypnutá nebo odpovídá dlouho, blok se prostě nezobrazí.
- Malé modely se mohou mýlit a některé jazyky ovládají hůře.

## Klávesové zkratky

- **F5** — obnovit stav disků.
- **F1** — otevřít nápovědu.
- **Ctrl + ,** — otevřít nastavení.

## Časté otázky

**Program nevidí disk.** Připojte ho znovu. Pokud ho nevidí ani jiné programy, problém je v kabelu, portu nebo v samotném disku.

**Je požadováno heslo správce.** Některé kontroly potřebují systémová práva. Když to zrušíte, kontrola se prostě nespustí.

**Chyb je hodně, ale disk je zelený.** Tak to má být, pokud jsou chyby staré a už nepřibývají. Více v části o počítadlech.

**Jak program úplně zavřít.** Pravým tlačítkem na ikonu v oznamovací oblasti → **Ukončit**. Když jen zavřete okno, sledování běží dál.

**Dá se pracovat z terminálu?** Ano, pro čtení údajů: `/opt/diskmanager/bin/diskmanager-cli status`. Všechny příkazy ukáže `--help`.

## Pro zkušené: postupy na úrovni Victoria

- **Kontrola povrchu** — čtení celého disku s mapou prodlev. Místa pomalejší než 150 ms se ještě čtou, ale s obtížemi. Data se nemění. Program si pamatuje pomalá a nečitelná místa a zpráva z další kontroly ukáže, která zůstala, zmizela nebo přibyla.
- **Obnova pomalých bloků** — pomalý blok se přečte a zapíše zpět se stejnými daty a disk sám rozhodne, zda sektor nahradit. Jen pro HDD bez USB adaptéru. Program oddíly sám odpojí a potom zase připojí. Po zápisu bloky znovu přečte a mapa ukáže novou dobu odezvy. Nejprve udělejte kopii: výpadek napájení při zápisu blok zničí.
- **Test polohování** — čtení se skoky hlav. Rovnoměrných 5–15 ms je u HDD normální, velký rozptyl svědčí o opotřebené mechanice. Data se nemění.
- **AAM** — staré nastavení „tišeji, nebo rychleji“. Disky novější než z roku 2010 ho většinou ignorují.
- **HPA a DCO** — skrytá oblast a tovární nastavení kapacity. Jen zobrazení: odstranění může poškodit oddíly.
- **Heslo disku (ATA Security)** — zobrazuje se jen stav: zapomenuté heslo disk navždy zablokuje.

**Co program záměrně nedělá:** nepracuje přímo s porty řadiče, nemění servisní tabulky firmwaru a nevypíná hlavy. K tomu je potřeba laboratorní vybavení, jako je PC-3000.
