# What the API does not offer

Everything that changes your data has a route in the API. The window of the app can do a few more things. They belong to the window, so a script does not need them. A test compares this list with the app. When you add something to the window, add its line here as well: everybody may change this file.

| Part of the window | What it does | In a script |
| --- | --- | --- |
| `api.request` | Carries a call from a screen to the engine | Send the call yourself |
| `api.cancel` | Gives up a call that is under way | Close the connection |
| `api.upload` | Sends a chosen file to a route | Send the file as the body of the request |
| `api.download` | Saves an answer to a chosen file | Write the answer to a file |
| `events.subscribe` | Listens to the events of the engine | `GET /api/v1/core/events` |
| `files.choose` | Opens the window that asks for a file or a folder | Name the file yourself |
| `files.chooseSave` | Opens the window that asks where to save | Name the file yourself |
| `files.fromDrop` | Takes files that you drop on the window | Name the files yourself |
| `files.release` | Forgets a chosen file | Not needed |
| `files.write` | Saves a picture of a chart | Not possible. The numbers of a chart come from its route |
| `notifications.show` | Shows a message of the operating system | Use a tool of your system |
| `app.info` | Name, version and colours of the app | `GET /api/v1/core/health` has the version |
| `app.openLink` | Opens an address in your browser, after a question | Not needed |
| `app.setTheme` | Light or dark colours | Not needed |
| `app.onCommand` | Hears what you choose in the menu | Not needed |
| `engine.state` | Says whether the engine runs | `GET /api/v1/core/health` |
| `engine.onState` | Hears when the engine starts or stops | `GET /api/v1/core/health` |
| `engine.retry` | Starts the engine again after an error | Start the app again |
| `background.settings` | Shows whether jobs keep the computer awake, and whether the app starts when you log in | Set it in the app |
| `background.change` | Changes these settings | Set it in the app. `POST /api/v1/core/jobs/{job_id}/pause` pauses one job |
| `background.away` | Says since when no window was open while jobs worked | `GET /api/v1/core/jobs` has the times |
| `background.seen` | Remembers that you have seen what happened in that time | Not needed |
| `background.jobs` | Shows the jobs at work as the window knew them a moment ago, without a call | `GET /api/v1/core/jobs` |
| `background.endedRuns` | Lists the training runs that ended while no window was open | `GET /api/v1/training/runs` |
| `updates.state` | Shows whether the app looks for updates, and what it found | See it in the app |
| `updates.onState` | Hears when that changes | Not needed |
| `updates.change` | Changes the settings for updates | Set it in the app |
| `updates.look` | Asks the update address now | Do it in the app |
| `updates.load` | Loads and checks the version that was found | Do it in the app |
| `updates.install` | Installs it and starts the app again | Do it in the app |
| `updates.fromFile` | Installs a version from a file | Run the installer yourself |
| `updates.goBack` | Goes back to the version before | Do it in the app |
| `updates.seen` | Remembers that you have seen the news about a version | Not needed |
| `backups.state` | Shows the last backup, and whether one is due | See it in the app |
| `backups.onState` | Hears when that changes | Not needed |
| `backups.make` | Saves a backup of the open workspace, encrypted with your password | Do it in the app. Your password then goes to no other program |
| `backups.schedule` | Makes backups into a folder every day or every week | Set it in the app |
| `backups.remindLater` | No reminder for a week | Not needed |
| `backups.check` | Reads a whole backup and says what is in it | Do it in the app |
| `backups.restore` | Restores that backup as a new workspace | Do it in the app |
| `backups.cancel` | Stops a backup or a restore | Do it in the app |
| `backups.forget` | Forgets the backup that was checked | Not needed |
| `diagnostics.open` | Opens the window with the file for support | Do it in the app |
| `diagnostics.collect` | Collects what goes into this file | Do it in the app. A person has to read it before it is saved |
| `diagnostics.lines` | Shows a part of it | See it in the app |
| `diagnostics.save` | Saves the parts that you chose | Do it in the app |
| `organisation.state` | Shows what your organisation has set for this computer | See it in the app |
| `organisation.onState` | Hears when that changes | Not needed |
| `servers.state` | Shows the team servers that the app knows, and whether you are signed in | See it in the app |
| `servers.onState` | Hears when that changes | Not needed |
| `servers.look` | Checks the certificate and the version of a team server | Your tool checks the certificate itself |
| `servers.add` | Adds a team server to the list of the app | Use the address of the server in your script |
| `servers.remove` | Takes it out of the list, and signs out there | Not needed |
| `servers.use` | Works on this team server, or on this computer | Send the call to the address you want |
| `servers.signIn` | Signs you in to a team server with your browser | Not needed. A script calls with a key |
| `servers.giveCode` | Ends the sign-in with the code from the browser | Not needed |
| `servers.giveKey` | Gives the key of a server with one key, or the code of the first setup | Send the key with each call |
| `servers.enterInEmergency` | Signs an admin in when the login service of the company does not work | Do it in the app |
| `servers.cancelSignIn` | Stops a sign-in | Not needed |
| `servers.signOut` | Ends your session on the server | Not needed |
