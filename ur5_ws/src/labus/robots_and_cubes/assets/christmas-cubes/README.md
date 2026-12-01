# Božićne kocke

| Boja | Motiv | Za ispis | Uređivanje u FreeCAD-u |
| --- | --- | --- | --- |
| Zelena | Božićno drvce | [STL](stl/green-bozicno-drvce.stl) | [FCStd](cad/green-bozicno-drvce.FCStd) |
| Crvena | Poklon | [STL](stl/red-poklon.stl) | [FCStd](cad/red-poklon.FCStd) |
| Plava | Pahuljica | [STL](stl/blue-pahuljica.stl) | [FCStd](cad/blue-pahuljica.FCStd) |
| Crna | Zvonce | [STL](stl/black-zvonce.stl) | [FCStd](cad/black-zvonce.FCStd) |
| Bijela | Snjegović | [STL](stl/white-snjegovic.stl) | [FCStd](cad/white-snjegovic.FCStd) |

Baza svake kocke ima 50 × 50 × 50 mm. Motiv je širok ili visok do 35 mm
i uzdignut 2,5 mm. Ukupna visina je 52,5 mm. U sliceru postavi ravnu bazu
na podlogu i motiv okreni prema gore. Za dvobojni ispis možeš predvidjeti
promjenu filamenta na početku reljefa.

U FreeCAD-u u stablu modela uredi dimenzije objekta **Baza kocke**, obris
u skici **Obris motiva** ili visinu objekta **Reljef**. Skica ostaje
centrirana na gornjoj plohi baze. Za ponovni izvoz svih modela pokreni
[build_models.py](build_models.py) u Python okruženju s FreeCAD modulima.
Igra i izvoz koriste iste [obrise motiva](../../web/robots_and_cubes_web/src/christmas.json).

Aktualna konfiguracija igre navodi kocke od 60 mm. Prije uporabe ovog seta
na robotu uskladi dimenzije kocke i provjeri visinu zahvata i postavke hvataljke.
