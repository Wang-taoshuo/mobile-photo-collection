// Wait for the IndexedDB transaction to commit before releasing a captured image.
let database;

function openStore() {
  if (!database) {
    database = new Promise((resolve, reject) => {
      const request = indexedDB.open("mobile-photo-demo-outbox", 1);
      request.onupgradeneeded = () => {
        const store = request.result.createObjectStore("captures", { keyPath: "id" });
        store.createIndex("owner", "owner");
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => { db.close(); database = undefined; };
        resolve(db);
      };
      request.onerror = () => reject(request.error);
    }).catch(error => { database = undefined; throw error; });
  }
  return database;
}

async function transact(mode, operation) {
  const db = await openStore();
  return new Promise((resolve, reject) => {
    const tx = db.transaction("captures", mode);
    const request = operation(tx.objectStore("captures"));
    tx.oncomplete = () => resolve(request.result);
    tx.onabort = () => reject(tx.error || request.error || Error("無法保存影像"));
    tx.onerror = () => reject(tx.error || request.error);
  });
}

export async function pendingFor(owner) {
  const records = await transact("readonly", store => store.index("owner").getAll(owner));
  return records.sort((a, b) => a.saved_at.localeCompare(b.saved_at));
}

export const saveCapture = record => transact("readwrite", store => store.put(record));
export const removeCapture = id => transact("readwrite", store => store.delete(id));
