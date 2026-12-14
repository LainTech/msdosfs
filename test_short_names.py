"""Compile the FSKit alias and rename paths with in-memory directory blocks on macOS."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
KMOD = ROOT / 'msdosfs.kextproj/msdosfs.kmodproj'


def section(source, start, end):
    pos = source.index(start)
    return source[pos:source.index(end, pos)]


def harness():
    item = (ROOT / 'msdos_appex/msdosItem.m').read_text()
    header = (ROOT / 'msdos_appex/msdosItem.h').read_text()
    directory = (ROOT / 'msdos_appex/DirItem.m').read_text()
    volume = (ROOT / 'msdos_appex/FATVolume.m').read_text()
    conv = (KMOD / 'msdosfs_conv.c').read_text()
    return r'''
#import <Foundation/Foundation.h>
#import <sys/param.h>
#import "direntry.h"
#define os_log_error(...)
#define fs_errorForPOSIXError(n) [NSError errorWithDomain:NSPOSIXErrorDomain code:(n) userInfo:nil]
struct unistr255 { uint16_t length, chars[255]; };
typedef int iterateDirStatus, dirEntryType, FSItemType;
enum { iterateDirContinue, iterateDirStop, iterateDirOptionShortNamesOnly, FATDirEntryFound,
       FATDirEntryEmpty, FATDirEntryDeleted, FSItemAttributeMode, FSItemTypeDirectory, FSItemTypeSymlink };
''' + section(conv, 'static u_char\nunilsb2dos', 'size_t msdosfs_dos2unicodefn') + section(
        conv, 'int msdosfs_unicode_to_dos_name', '/*\n * Convert a Unicode character') + conv[
        conv.index('u_int8_t msdosfs_winChksum'): ] + section(
        item, '#define MAX_AMOUNT_OF_SHORT_GENERATION_NUM', '\n') + r'''
@interface DirEntryData : NSObject
@property NSMutableData *data;
@property uint16_t numberOfDirEntries;
@property uint64_t firstEntryOffsetInDir;
@property int type;
@end
@implementation DirEntryData
- (instancetype)init { self = [super init]; _data = [NSMutableData dataWithLength:32]; return self; }
- (uint8_t *)getName { return self.data.mutableBytes; }
- (void)setName:(uint8_t *)name { memcpy(self.data.mutableBytes, name, 11); }
- (void)setLowerCaseFlags:(uint8_t)flags { ((struct dosdirentry *)self.data.mutableBytes)->deLowerCase = flags; }
@end
typedef DirEntryData MsdosDirEntryData;
@interface FSFileName : NSObject
@property NSString *text;
@property NSData *data;
@end
@implementation FSFileName
@end
@interface FATItem : NSObject
@property DirEntryData *entryData;
@property FSFileName *name;
@property uint32_t firstCluster;
@end
@implementation FATItem
+ (id)dynamicCast:(id)item { return nil; }
@end
typedef FATItem SymLinkItem;
@interface FSItemAttributes : NSObject
@end
@implementation FSItemAttributes
- (BOOL)isValid:(int)attr { return YES; }
@end
@interface DirItem : NSObject
@property NSMutableArray<NSMutableData *> *rows;
@property unsigned scans, deletes;
@property BOOL failScan, failWrite;
@property uint64_t offsetForNewEntry, dirVersion;
@end
@implementation DirItem
@end
''' + section(header, '@interface MsdosDirItem:', '@end') + r'''
@end
@implementation MsdosDirItem
- (MsdosDirItem *)volume { return self; }
- (id)systemInfo { return self; }
- (BOOL)isClusterValid:(uint32_t)c { return YES; }
- (uint32_t)dirEntrySize { return 32; }
- (void)updateModificationTimeOnCreateRemove {}
- (void)nameToUnistr:(FSFileName *)name flags:(int)flags
        replyHandler:(void (^)(NSError *, struct unistr255))reply {
    struct unistr255 u = {name.text.length};
    [name.text getCharacters:u.chars range:NSMakeRange(0, u.length)];
    reply(nil, u);
}
- (void)iterateFromOffset:(uint64_t)offset options:(int)options
             replyHandler:(iterateDirStatus (^)(NSError *, dirEntryType, uint64_t,
                                                struct unistr255 *, DirEntryData *))visit {
    self.scans++;
    assert(options == iterateDirOptionShortNamesOnly);
    for (NSMutableData *row in self.rows) {
        const struct dosdirentry *raw = row.bytes;
        if (raw->deAttributes == ATTR_WIN95) continue;
        DirEntryData *entry = [DirEntryData new];
        entry.data = row;
        int kind = raw->deName[0] == SLOT_DELETED ? FATDirEntryDeleted : FATDirEntryFound;
        if (visit(nil, kind, offset, NULL, entry) == iterateDirStop) return;
        offset += 32;
    }
    visit(self.failScan ? fs_errorForPOSIXError(EIO) : nil, FATDirEntryEmpty, offset, NULL, nil);
}
- (void)findFreeSlots:(unsigned)n useOffsetHint:(BOOL)use offsetHint:(uint64_t)hint
         replyHandler:(void (^)(NSError *, uint64_t, bool))reply {
    reply(nil, self.rows.count * 32, false);
}
- (void)iterateDirEntriesAtOffset:(uint64_t)offset numEntries:(unsigned)n shouldWriteToDisk:(BOOL)write
                    replyHandler:(void (^)(NSError *, void *))reply {
    if (self.failWrite) return reply(fs_errorForPOSIXError(EIO), NULL);
    for (NSUInteger i = offset / 32; i < offset / 32 + n; i++) {
        if (i == self.rows.count) [self.rows addObject:[NSMutableData dataWithLength:32]];
        reply(nil, self.rows[i].mutableBytes);
    }
}
- (NSError *)writeDirEntryDataToDisk:(DirEntryData *)entry {
    if (self.failWrite) return fs_errorForPOSIXError(EIO);
    self.rows[entry.firstEntryOffsetInDir / 32] = entry.data.mutableCopy;
    return nil;
}
''' + section(item, '-(NSError * _Nullable)loadShortNames', '// Update given start cluster') + r'''
    reply(nil, dirEntryData);
}
''' + section(item, '-(NSError *)writeDirEntriesToDisk:', 'switch (name.length)') + section(
        item, '// Calculate checksum to put', '-(NSError *)writeDirEntryDataToDisk:') + section(
        item, '-(NSError *)markDirEntriesAsDeleted:', '-(NSError *)verifyCookieOffset:') + section(
        directory, '-(void)createNewDirEntryNamed:', '-(void)iterateDirEntriesAtOffset:') + r'''
- (NSError *)markDirEntriesAsDeletedAndUpdateMtime:(FATItem *)item {
    self.deletes++;
    return [self markDirEntriesAsDeleted:item];
}
// Exercise the actual preflight and case-only branch. Model the subsequent
// unlink and insertion without the volume's cluster and item caches.
- (NSError *)insert:(NSString *)text source:(FATItem *)sourceItem target:(FATItem *)overFatItem {
    FSFileName *destinationName = [FSFileName new];
    destinationName.text = text;
    destinationName.data = [text dataUsingEncoding:NSUTF8StringEncoding];
    FSItemAttributes *sourceAttr = [FSItemAttributes new];
    MsdosDirItem *dstDirItem = self, *sourceDirItem = self;
    FATItem *sourceFatItem = sourceItem;
    DirEntryData *sourceDirEntryData = sourceItem.entryData;
    DirEntryData *toDirEntryData = overFatItem.entryData;
    DirEntryData *preparedEntry = nil;
    struct unistr255 unicodeName;
    __block NSError *err = nil;
    if (!sourceItem && !overFatItem) {
        [self createNewDirEntryNamed:destinationName type:0 attributes:sourceAttr firstDataCluster:0
                       replyHandler:^(NSError *e, uint64_t offset) { err = e; }];
        return err;
    }
''' + section(volume, 'err = [dstDirItem prepareDirEntryNamed:',
              '[self->_itemCache removeItem:overFatItem]') + r'''
    }
    [self writeNewDirEntry:preparedEntry name:unicodeName replyHandler:^(NSError *e, uint64_t offset) { err = e; }];
    if (!err && sourceItem) err = [self markDirEntriesAsDeleted:sourceItem];
exit:
    return err;
}
@end

static MsdosDirItem *directory(void) {
    MsdosDirItem *d = [MsdosDirItem new];
    d.rows = [NSMutableArray array];
    d.nextShortNameGeneration = 2;
    return d;
}
static FATItem *seed(MsdosDirItem *d, const char *alias) {
    FATItem *f = [FATItem new];
    f.entryData = [DirEntryData new];
    f.entryData.firstEntryOffsetInDir = d.rows.count * 32;
    f.entryData.numberOfDirEntries = 1;
    memcpy(f.entryData.data.mutableBytes, alias, 11);
    [d.rows addObject:f.entryData.data.mutableCopy];
    return f;
}
static void check(MsdosDirItem *d, NSUInteger count) {
    NSMutableSet *seen = [NSMutableSet set];
    NSUInteger pending = 0;
    for (NSUInteger i = 0; i < d.rows.count; i++) {
        NSData *row = d.rows[i];
        const struct dosdirentry *raw = row.bytes;
        if (raw->deName[0] == SLOT_DELETED) continue;
        if (raw->deAttributes == ATTR_WIN95) {
            pending++;
            continue;
        }
        NSData *alias = [row subdataWithRange:NSMakeRange(0, 11)];
        assert(![seen containsObject:alias]);
        [seen addObject:alias];
        unsigned char sum = 0;
        for (int j = 0; j < 11; j++) sum = ((sum >> 1) | (sum << 7)) + ((uint8_t *)row.bytes)[j];
        if (pending) {
            for (NSUInteger j = 1; j <= pending; j++) {
                const struct winentry *lfn = d.rows[i-j].bytes;
                assert(lfn->weChksum == sum && lfn->weCnt == (j | (j == pending ? WIN_LAST : 0)));
            }
            pending = 0;
        }
    }
    assert(!pending && seen.count == count);
}
#define add(d, n) assert(![d insert:(n) source:nil target:nil])
int main(void) {
    @autoreleasepool {
        NSString *a = @"Тестовый А.Б._Примеры ввода.epub";
        NSString *b = @"Код Б._Испытание.epub";
        for (NSString *second in @[b, [@"._" stringByAppendingString:a]]) {
            MsdosDirItem *d = directory();
            add(d, a);
            add(d, second);
            check(d, 2);
            assert(d.scans == 1 && d.rows.count > 2);
        }
        MsdosDirItem *d = directory();
        seed(d, "______~3EPU");
        add(d, a);
        add(d, b);
        assert(!memcmp(d.rows.lastObject.bytes, "______~4EPU", 11));
        check(d, 3);
        d = directory();
        d.nextShortNameGeneration = 999999;
        seed(d, "_~999999EPU");
        seed(d, "______~0EPU");
        add(d, a);
        assert(!memcmp(d.rows.lastObject.bytes, "______~1EPU", 11));
        d = directory();
        d.nextShortNameGeneration = 999999;
        add(d, a);
        add(d, b);
        assert(!memcmp(d.rows.lastObject.bytes, "______~0EPU", 11));
        check(d, 2);
        assert(!memcmp(d.rows[msdosfs_winSlotCnt(NULL, (int)a.length)].bytes, "_~999999EPU", 11));
        d = directory();
        add(d, a);
        add(d, @"______~3.EPU");
        add(d, b);
        assert(!memcmp(d.rows.lastObject.bytes, "______~4EPU", 11));
        check(d, 3);
        puts("LFN, sidecar, occupied suffixes and rollover passed");

        d = directory();
        FATItem *f = seed(d, "REPORT  TXT");
        assert([d insert:@"report.txt" source:nil target:nil].code == EEXIST);
        assert(![d markDirEntriesAsDeleted:f]);
        add(d, @"report.txt");
        check(d, 1);
        d = directory();
        f = seed(d, "FILE~1  TXT");
        d.failScan = YES;
        assert([d insert:@"file~1.txt" source:nil target:f].code == EIO);
        assert(!d.deletes && !d.shortNames && [d.rows[0] isEqual:f.entryData.data]);
        d.failScan = NO;
        d.failWrite = YES;
        assert([d insert:@"file~1.txt" source:f target:nil].code == EIO);
        assert([d.rows[0] isEqual:f.entryData.data]);
        d.failWrite = NO;
        assert(![d insert:@"file~1.txt" source:f target:nil]);
        assert(d.rows.count == 1 && ((struct dosdirentry *)d.rows[0].bytes)->deLowerCase == 24);
        assert(![d insert:@"File~1.txt" source:f target:nil]);
        check(d, 1);
        d = directory();
        f = seed(d, "REPORT  TXT");
        FATItem *other = seed(d, "REPORT  TXT");
        assert([d insert:@"report.txt" source:nil target:f].code == EEXIST);
        assert(!d.deletes && ![d markDirEntriesAsDeleted:other]);
        assert(![d insert:@"report.txt" source:nil target:f]);
        check(d, 1);
        d.failWrite = YES;
        assert([d insert:a source:nil target:nil].code == EIO && !d.shortNames);
        d.failWrite = NO;
        add(d, a);
        check(d, 2);
        d = directory();
        f = seed(d, "REPORT  TXT");
        assert(![d loadShortNames]);
        d.failWrite = YES;
        assert([d markDirEntriesAsDeleted:f].code == EIO && !d.shortNames);
        d.failWrite = NO;
        assert([d insert:@"report.txt" source:nil target:nil].code == EEXIST);
        assert(d.scans == 2);
        puts("Literal collision, deletion, rename, replacement and I/O errors passed");

        d = directory();
        for (int i = 0; i < 1024; i++) {
            NSString *literal = [NSString stringWithFormat:@"A%05d~1.TXT", i];
            add(d, literal);
        }
        assert(d.scans == 1);
        check(d, 1024);
        puts("1024 literal names sharing ~1, one scan");

        d = directory();
        dispatch_queue_t queue = dispatch_queue_create("test.directory", DISPATCH_QUEUE_SERIAL);
        dispatch_apply(4096, DISPATCH_APPLY_AUTO, ^(size_t i) {
            NSString *name = [NSString stringWithFormat:@"abcdefgh%zu.epub", i];
            dispatch_sync(queue, ^{ add(d, name); });
        });
        check(d, 4096);
        assert(d.scans == 1);
        puts("4096 requests on a serial directory queue, one scan");
    }
}
'''


class ShortNames(unittest.TestCase):
    def test_allocator(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'allocator.m'
            source.write_text(harness())
            subprocess.run(['clang', '-Wall', '-Werror', '-fobjc-arc', '-framework', 'Foundation', '-I', KMOD,
                            source, '-o', 'allocator'], cwd=tmp, check=True)
            subprocess.run(['./allocator'], cwd=tmp, check=True)


if __name__ == '__main__':
    unittest.main()
