"""Everyday words, brand names and abbreviations -> wording used in the dataset's vocabulary.

"a | b" means the phrase could be either, so the user is asked. Written by hand; it only helps
find terms and can never add one the vocabulary does not offer.
"""

CONDITIONS = {
    "type 2 diabetes": "diabetes", "type ii diabetes": "diabetes", "t2dm": "diabetes", "t2d": "diabetes",
    "diabetes mellitus": "diabetes", "type 2 diabetes mellitus": "diabetes", "diabetic": "diabetes",
    "high blood pressure": "hypertension", "hypertensive": "hypertension",
    "heart attack": "myocardial infarction", "afib": "atrial fibrillation",
    "heart failure": "chronic congestive heart failure", "chf": "chronic congestive heart failure",
    "heart disease": "coronary heart disease", "coronary artery disease": "coronary heart disease",
    "copd": "chronic obstructive bronchitis | pulmonary emphysema",
    "high cholesterol": "hyperlipidemia", "high triglycerides": "hypertriglyceridemia",
    "kidney disease": "chronic kidney disease | diabetic renal disease", "ckd": "chronic kidney disease",
    "diabetic kidney disease": "diabetic renal disease", "diabetic nephropathy": "diabetic renal disease",
    "diabetic neuropathy": "neuropathy type 2 diabetes mellitus",
    "depression": "major depression disorder", "adhd": "child attention deficit disorder",
    "ear infection": "otitis media", "sore throat": "acute viral pharyngitis | streptococcal sore throat",
    "strep throat": "streptococcal sore throat", "uti": "urinary tract infection",
    "hay fever": "seasonal allergic rhinitis", "eczema": "atopic dermatitis", "gallstones": "cholelithiasis",
    "obese": "obesity", "severe obesity": "body mass index 40 severely obese",
    "morbid obesity": "body mass index 40 severely obese", "underactive thyroid": "hypothyroidism",
    "seizures": "seizure disorder", "high blood sugar": "hyperglycemia", "smoker": "smokes tobacco daily",
    "smoking": "smokes tobacco daily", "alcohol abuse": "alcoholism", "overdose": "drug overdose",
    "dementia": "alzheimer disease", "pregnant": "pregnancy", "pre diabetes": "prediabetes",
}
DRUGS = {
    "paracetamol": "acetaminophen", "tylenol": "acetaminophen", "glucophage": "metformin", "advil": "ibuprofen",
    "motrin": "ibuprofen", "aleve": "naproxen", "lipitor": "atorvastatin", "zocor": "simvastatin",
    "zestril": "lisinopril", "prinivil": "lisinopril", "norvasc": "amlodipine", "plavix": "clopidogrel",
    "coumadin": "warfarin", "prozac": "fluoxetine", "zoloft": "sertraline", "cymbalta": "duloxetine",
    "lyrica": "pregabalin", "synthroid": "levothyroxine", "lasix": "furosemide", "hctz": "hydrochlorothiazide",
    "cozaar": "losartan", "diovan": "valsartan", "entresto": "sacubitril / valsartan", "coreg": "carvedilol",
    "oxycontin": "oxycodone", "percocet": "acetaminophen / oxycodone", "vicodin": "acetaminophen / hydrocodone",
    "salbutamol": "albuterol", "ventolin": "albuterol", "adrenaline": "epinephrine", "aricept": "donepezil",
    "alendronate": "alendronic acid", "fosamax": "alendronic acid", "valium": "diazepam", "klonopin": "clonazepam",
    "benadryl": "diphenhydramine", "claritin": "loratadine", "allegra": "fexofenadine",
    "augmentin": "amoxicillin / clavulanate", "vitamin b12": "cyanocobalamin", "vitamin d": "cholecalciferol",
    "iron supplement": "ferrous sulfate",
}
LABS = {
    "hba1c": "hemoglobin a1c", "a1c": "hemoglobin a1c", "hb a1c": "hemoglobin a1c",
    "glycated hemoglobin": "hemoglobin a1c", "haemoglobin a1c": "hemoglobin a1c", "blood sugar": "glucose",
    "blood glucose": "glucose", "bmi": "body mass index", "ldl": "low density lipoprotein cholesterol",
    "ldl cholesterol": "low density lipoprotein cholesterol", "hdl": "high density lipoprotein cholesterol",
    "hdl cholesterol": "high density lipoprotein cholesterol", "cholesterol": "total cholesterol",
    "egfr": "estimated glomerular filtration rate", "gfr": "estimated glomerular filtration rate",
    "systolic": "systolic blood pressure", "systolic bp": "systolic blood pressure",
    "diastolic": "diastolic blood pressure", "diastolic bp": "diastolic blood pressure",
    "psa": "prostate specific ag", "pulse": "heart rate", "weight": "body weight", "height": "body height",
    "lvef": "left ventricular ejection fraction", "bun": "urea nitrogen", "haemoglobin": "hemoglobin",
    "wbc": "white blood cell | leukocytes", "rbc": "red blood cell | erythrocytes volume in blood",
    "t score": "dxa bone density", "bone density": "dxa bone density", "acr": "microalbumin creatinine ratio",
}
