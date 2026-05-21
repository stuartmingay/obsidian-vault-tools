### Migration from Evernote to Obsidian
I've used Evernote for about 14 years. I think it's great and probably worth the monthly fee if you want the features it offers. I have wanted to move away for a while but it took me while to find the right tool. Here are some notes I made about moving to Obsidian from Evernote and converting the notes into markdown etc.

#### Use Case for Evernote to Replicate in Obsidian
My use of Evernote is probably different from yours, so I want to outline what features I use(d) of Evernote that I am looking to recreate or improve on in Obsidian. 
Remember, before you migrate away, these features are provided to you in Evernote as part of your subscription:

1. OCR on images and PDFs including handwriting
2. Preview of PDFs in notes, for manuals etc
3. Tasks written into notes and collated in  dashboards, something Evernote is pretty limited on TBH
4. Email address to receive notes or any emails etc
5. Web clipper that does a reasonable job
6. Reliable syncing between devices
7. Mobile app
8. Ability to scan paper documents into the database
9. AI prompts
#### Requirements for Migration
##### Evernote
1. Desktop version of Evernote to export notebooks to .enex files
##### Obsidian
1. Obsidian - he scripts are designed for use with a single resources folder called "\_resources" at the root of your vault
2. An environment to run python script. See the "man" pages of the scripts for library requirements
3. For OCR and AI, a Mistral AI account or similar. Will cost money to use
4. Obsidian Sync - the only sync engine that works properly IMHO. Costs money. Covers point 6 in my requirements. I tried other plugins that synced with Google Drive etc. but with multiple devices things broke every day
#### Migration Process Overview
1. Export notes to .enex
2. Install Obsidian (we'll add the plugins later. There are only 5 to worry about)
	1. Default location for attachments should be the single "\_resources" folder at the root of your vault. Settings > Files and links > Default location for new attachments > "In the folder specified below" \_resources)
3. Create new empty vault in Obsidian (see notes on suggested setup).
	1. Turn **OFF** Syncing in the core plugins before running any scripts 
	2. You may want to delete the Welcome.md created by default
4. Run "enex_to_obsidian.py" script to convert your Evernote notes to markdown with Obsidian related preferences. This includes adding the "!" before attached documents, which means they preview in the note. This covers point 2 in my requirements
5. Run "ocr-vault.py" script to OCR all notes if required. Costs money. This will OCR each document and image in your vault and place an expandable OCR Text in the note with the document
#### Plugins
1. Notebook Navigator - configure to hide your resources folders, such as "\_resources"
2. OCR Extractor + Tesseract - needs api key from a provider like Mistral and Tesseract installed locally. This covers point 1 in the requirements. You can tell it to OCR any attachment added to a note if you want
3. Omnisearch - good searching. It's setup page talks about integrating with Text Tractor plugin, but that plugin is not being maintained, and with the ocr-vault.py and OCR Extractor you don't need it
4. Tasks - very powerful task handling. Point 3 in my requirements
5. Copilot (no relation to the MS Copilot) - for AI capabilities on your vault. Point 9 covered. You need an API key for the chat prompt, which is just for general AI chat ad doesn't have the context of your vault. You also need another key to use an embedded QA chat which indexes your vault and allows you to prompt the AI and it to use the notes in your vault

##### Covering off other requirements
- The Obsidian Web Clipper does a good job. It seems to be a chrome extension that passes the web page to the defuddle library for conversion. It's not bad and covers point 5 in my requirements.
- There's a mobile app. Point 7 covered. I don't use Notebook Navigator in the mobile app just the normal Files view. Also, OCR Extractor does work, but Copilot AI I've yet to get working on mobile. It won't index on mobile but I should be able to use the index created on a desktop
- Scanning - I achieve this by using the Android Files app which scans, then sharing the resulting PDF to Obsidian, telling it to add it to the Daily Note. There is no way I have found to add it to a new note from the share screen without getting involved in MacroDroid or Tasker.
- Email address to send things to - I've not implemented anything here yet. Apparently I can use my Google email address plus any string and it still goes to my inbox, so I could use some automation to work with this.

