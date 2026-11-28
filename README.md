# DocumentFiller

This project was generated using [Angular CLI](https://github.com/angular/angular-cli) version 22.1.7.

## Development server

To start a local development server, run:

```bash
ng serve
```

Once the server is running, open your browser and navigate to `http://localhost:4200/`. The application will automatically reload whenever you modify any of the source files.

## Code scaffolding

Angular CLI includes powerful code scaffolding tools. To generate a new component, run:

```bash
ng generate component component-name
```

For a complete list of available schematics (such as `components`, `directives`, or `pipes`), run:

```bash
ng generate --help
```

## Building

To build the project run:

```bash
ng build
```

This will compile your project and store the build artifacts in the `dist/` directory. By default, the production build optimizes your application for performance and speed.

## Local document OCR

Russian Foreign Passport, Russian Internal Passport, Russian Birth Certificate, Russian Marriage Certificate, and UAE Residence Permit OCR run locally with Python 3.11, PaddlePaddle, and PaddleOCR. Select the matching document type in the application before recognizing a JPG, JPEG, PNG, or PDF file.

Create the isolated environment and install the pinned development dependencies:

```powershell
python -m venv .venv-ocr
.\.venv-ocr\Scripts\python.exe -m pip install -r ocr\requirements-build.txt
```

The OCR models are downloaded to the local PaddleX cache on first recognition. Recognized values are merged into the shared form without replacing non-empty OCR or manually entered values, so the five document types can be processed in any order. The certificate sections in the data panel expand after recognition and can be edited manually. Use **New user** to clear the form and current input while keeping the selected DOCX template.

The document and DOCX template pickers remember their last selected folders independently, including after the application is closed and reopened. Canceling a picker leaves its remembered folder unchanged. If a folder no longer exists, the picker opens in its usual location.

To check local OCR examples against values verified from the source documents, put the files in the document type directories under `ocr-fixtures-local/` and add an `expected.json` file there. The manifest maps each relative fixture path to its expected OCR fields. Use `null` for fields absent from the document.

```powershell
.\.venv-ocr\Scripts\python.exe ocr\check_fixtures.py
```

The check prints file and field names only. Git ignores the fixture directory and its manifest.

## Custom fields

Use **Add field** in the **Custom fields** section to create a text input. Enter a visible label and a template name such as `extraPhone`. Names must start with a Latin letter and contain only Latin letters, digits, or underscores. A name cannot duplicate a built-in or another custom field, regardless of letter case. Use `{extraPhone}` in a DOCX template to insert the current value. Custom fields can be deleted from the same section.

Field labels and template names are saved between application launches. Values are not saved: they start empty when the application reopens and are cleared by **New user**, while the field definitions remain available.

## Windows installer

Build the application, the standalone OCR runtime, and the NSIS installer:

```powershell
npm run package:win
```

The installer is created in `release`. It contains the Python runtime, PaddleOCR, the shared detector, and both recognition models, so the destination computer does not need Python, Node.js, or an internet connection. Russian passports and civil certificates use the bundled Cyrillic recognition model.

## DOCX templates

Select a `.docx` template after entering or recognizing personal data. The template can contain these placeholders:

```text
{surname}
{givenName}
{patronymic}
{dateOfBirth}
{placeOfBirth}
{currentNationality}
{sex}
{numberOfTravelDocument}
{internalPassportSeries}
{internalPassportNumber}
{subdivisionCode}
{authority}
{dateOfIssue}
{validUntil}
{issuedByCountry}
{residencepermitID}
{visaID}
{visaValidUntil}
{currentOccupation}
{employer}
{email}
{address}
{phone}
```

Birth certificate placeholders:

```text
{birthCertificateChildSurname}
{birthCertificateChildGivenName}
{birthCertificateChildPatronymic}
{birthCertificateChildDateOfBirth}
{birthCertificateChildPlaceOfBirth}
{birthCertificateFatherSurname}
{birthCertificateFatherGivenName}
{birthCertificateFatherPatronymic}
{birthCertificateFatherDateOfBirth}
{birthCertificateFatherCitizenship}
{birthCertificateFatherNationality}
{birthCertificateMotherSurname}
{birthCertificateMotherGivenName}
{birthCertificateMotherPatronymic}
{birthCertificateMotherDateOfBirth}
{birthCertificateMotherCitizenship}
{birthCertificateMotherNationality}
{birthCertificateRegistrationDate}
{birthCertificateRecordNumber}
{birthCertificateRegistryOffice}
{birthCertificateIssueDate}
{birthCertificateSeries}
{birthCertificateNumber}
```

Marriage certificate placeholders:

```text
{marriageCertificateSpouse1SurnameBefore}
{marriageCertificateSpouse1GivenNameBefore}
{marriageCertificateSpouse1PatronymicBefore}
{marriageCertificateSpouse1DateOfBirth}
{marriageCertificateSpouse1PlaceOfBirth}
{marriageCertificateSpouse1Citizenship}
{marriageCertificateSpouse1Nationality}
{marriageCertificateSpouse1SurnameAfter}
{marriageCertificateSpouse2SurnameBefore}
{marriageCertificateSpouse2GivenNameBefore}
{marriageCertificateSpouse2PatronymicBefore}
{marriageCertificateSpouse2DateOfBirth}
{marriageCertificateSpouse2PlaceOfBirth}
{marriageCertificateSpouse2Citizenship}
{marriageCertificateSpouse2Nationality}
{marriageCertificateSpouse2SurnameAfter}
{marriageCertificateMarriageDate}
{marriageCertificateRecordDate}
{marriageCertificateRecordNumber}
{marriageCertificateRegistryOffice}
{marriageCertificateIssueDate}
{marriageCertificateSeries}
{marriageCertificateNumber}
```

The application uses the current editable form values and asks where to save the filled document. `{numberOfTravelDocument}` is the foreign passport number; `{internalPassportSeries}` and `{internalPassportNumber}` are separate internal passport values. The internal passport has no `{validUntil}` value. Passport `{validUntil}` and residence-permit `{visaValidUntil}` are independent fields. Dates are written as `DD.MM.YYYY`. The certificate placeholders remain separate from passport fields and from each other. Review ambiguous OCR values in the certificate sections before generating a document; unreadable values remain empty.

## Running unit tests

To execute unit tests with the [Vitest](https://vitest.dev/) test runner, use the following command:

```bash
ng test
```

## Running end-to-end tests

For end-to-end (e2e) testing, run:

```bash
ng e2e
```

Angular CLI does not come with an end-to-end testing framework by default. You can choose one that suits your needs.

## Additional Resources

For more information on using the Angular CLI, including detailed command references, visit the [Angular CLI Overview and Command Reference](https://angular.dev/tools/cli) page.
