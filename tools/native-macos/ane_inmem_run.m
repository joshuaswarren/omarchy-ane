// ane_inmem_run.m - compile one MIL in process with this Mac's ANE compiler (AppleNeuralEngine
// _ANEInMemoryModel) and time evaluateWithQoS. A second native path for MILs that e5rt refuses.
//
// Build: clang -O2 -fobjc-arc -framework Foundation -framework IOSurface ane_inmem_run.m -o ane_inmem_run
// Run:   TMPDIR=<scratch>/tmp ane_inmem_run MIL WEIGHT_BIN OUT_DIR WARMUP REPEAT \
//          in:FILE:SURFACE_BYTES ... out:NAME:SURFACE_BYTES ...
// Inputs and outputs bind in MIL signature / return order. Each input file's bytes go to the start of
// its surface (zero padding after), so a dense tensor or a single padded row binds as is. Each output
// surface is written whole to OUT_DIR/NAME.bin. stdout: one JSON line with compile, load and per-call ms.
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <dlfcn.h>
#import <objc/message.h>

static IOSurfaceRef surface(size_t bytes) {
  NSDictionary *p = @{(id)kIOSurfaceWidth: @(bytes), (id)kIOSurfaceHeight: @1, (id)kIOSurfaceBytesPerElement: @1,
                      (id)kIOSurfaceBytesPerRow: @(bytes), (id)kIOSurfaceAllocSize: @(bytes),
                      (id)kIOSurfacePixelFormat: @0};
  return IOSurfaceCreate((__bridge CFDictionaryRef)p);
}

static double ms_since(CFAbsoluteTime t) { return (CFAbsoluteTimeGetCurrent() - t) * 1e3; }

// --stage-nonce-test: contract test for the per-open staging dir. aned resolves a
// staged model at exactly $TMPDIR/<hexStringIdentifier>, so two opens of one model
// (or, where the weights hash is absent from the ident, two same-structure models)
// shared one dir until the stage_nonce below made every ident unique. Asserts that
// two same-input opens get distinct idents and dirs and compile while both trees
// are live. Exit 0 = PASS.
static NSString *test_mil(void) {
  return @"program(1.3)\n[buildInfo = dict<string, string>({})]\n{\n"
   "  func main<ios18>(tensor<fp16, [1, 4, 128, 128]> x) {\n"
   "    int32 b = const()[name = string(\"b\"), val = int32(4)];\n"
   "    string pt = const()[name = string(\"pt\"), val = string(\"valid\")];\n"
   "    tensor<int32, [2]> st = const()[name = string(\"st\"), val = tensor<int32, [2]>([1, 1])];\n"
   "    tensor<int32, [4]> pd = const()[name = string(\"pd\"), val = tensor<int32, [4]>([0, 0, 0, 0])];\n"
   "    tensor<int32, [2]> dl = const()[name = string(\"dl\"), val = tensor<int32, [2]>([1, 1])];\n"
   "    int32 gp = const()[name = string(\"gp\"), val = int32(1)];\n"
   "    tensor<fp16, [1, 64, 32, 32]> packed = space_to_depth(x = x, block_size = b)[name = string(\"packed\")];\n"
   "    tensor<fp16, [64, 64, 1, 1]> w = const()[name = string(\"w\"), val = tensor<fp16, [64, 64, 1, 1]>(BLOBFILE(path = string(\"@model_path/weights/weight.bin\"), offset = uint64(64)))];\n"
   "    tensor<fp16, [1, 64, 32, 32]> c = conv(dilations = dl, groups = gp, pad = pd, pad_type = pt, strides = st, weight = w, x = packed)[name = string(\"c\")];\n"
   "    tensor<fp16, [1, 4, 128, 128]> y = depth_to_space(x = c, block_size = b)[name = string(\"y\")];\n"
   "  } -> (y);\n}\n";
}

static NSData *test_weights(void) {
  const NSUInteger ch = 64;
  NSMutableData *blob = [NSMutableData dataWithLength:128 + ch * ch * sizeof(_Float16)];
  uint8_t *h = (uint8_t *)blob.mutableBytes;
  const uint32_t fileVersion = 1, chunkCount = 2, magic = 0xDEADBEEF;
  const uint64_t payloadLength = ch * ch * sizeof(_Float16), payloadOffset = 128;
  memcpy(h, &fileVersion, sizeof(fileVersion));
  memcpy(h + 4, &chunkCount, sizeof(chunkCount));
  memcpy(h + 64, &magic, sizeof(magic));
  memcpy(h + 72, &payloadLength, sizeof(payloadLength));
  memcpy(h + 80, &payloadOffset, sizeof(payloadOffset));
  _Float16 *w = (_Float16 *)(h + payloadOffset);
  for (NSUInteger o = 0; o < ch; ++o)
    for (NSUInteger i = 0; i < ch; ++i) w[o * ch + i] = (_Float16)(o == i ? 1 : 0);
  return blob;
}

static id test_model(NSData *mil, NSData *weights) {
  NSDictionary *weightMap = @{@"@model_path/weights/weight.bin": @{@"offset": @0, @"data": weights}};
  NSData *optionsPlist = [NSPropertyListSerialization
      dataWithPropertyList:@{@"stage_nonce": NSUUID.UUID.UUIDString}
                    format:NSPropertyListBinaryFormat_v1_0 options:0 error:nil];
  id descriptor = ((id (*)(Class, SEL, id, id, id))objc_msgSend)(
      NSClassFromString(@"_ANEInMemoryModelDescriptor"),
      @selector(modelWithMILText:weights:optionsPlist:), mil, weightMap, optionsPlist);
  return ((id (*)(Class, SEL, id))objc_msgSend)(NSClassFromString(@"_ANEInMemoryModel"),
      @selector(inMemoryModelWithDescriptor:), descriptor);
}

static int stage_nonce_test(void) {
  NSData *mil = [test_mil() dataUsingEncoding:NSUTF8StringEncoding];
  NSData *weights = test_weights();
  id m1 = test_model(mil, weights), m2 = test_model(mil, weights);
  if (!m1 || !m2) { fprintf(stderr, "FAIL: model creation\n"); return 1; }
  NSString *id1 = ((id (*)(id, SEL))objc_msgSend)(m1, @selector(hexStringIdentifier));
  NSString *id2 = ((id (*)(id, SEL))objc_msgSend)(m2, @selector(hexStringIdentifier));
  NSString *dir1 = [NSTemporaryDirectory() stringByAppendingPathComponent:id1];
  NSString *dir2 = [NSTemporaryDirectory() stringByAppendingPathComponent:id2];
  int fails = 0;
  if ([id1 isEqualToString:id2] || [dir1 isEqualToString:dir2]) {
    fprintf(stderr, "FAIL: per-open nonces share ident/dir\n"); ++fails;
  }
  NSFileManager *fm = NSFileManager.defaultManager;
  for (id pair in @[@{@"m": m1, @"d": dir1}, @{@"m": m2, @"d": dir2}]) {
    NSString *dir = pair[@"d"];
    [fm createDirectoryAtPath:[dir stringByAppendingPathComponent:@"weights"]
        withIntermediateDirectories:YES attributes:nil error:nil];
    [mil writeToFile:[dir stringByAppendingPathComponent:@"model.mil"] atomically:YES];
    [weights writeToFile:[dir stringByAppendingPathComponent:@"weights/weight.bin"] atomically:YES];
    NSError *error = nil;
    if (!((BOOL (*)(id, SEL, unsigned int, id, NSError **))objc_msgSend)(
        pair[@"m"], @selector(compileWithQoS:options:error:), 21, @{}, &error)) {
      fprintf(stderr, "FAIL: compile %s\n", error.description.UTF8String); ++fails;
    }
  }
  if (![fm fileExistsAtPath:[dir1 stringByAppendingPathComponent:@"model.mil"]]) {
    fprintf(stderr, "FAIL: second open disturbed first staging dir\n"); ++fails;
  }
  [fm removeItemAtPath:dir1 error:nil];
  [fm removeItemAtPath:dir2 error:nil];
  if (fails) { fprintf(stderr, "FAIL: %d checks failed\n", fails); return 1; }
  printf("PASS: unique staging dirs, concurrent compile OK\n");
  return 0;
}

int main(int argc, char **argv) {
  @autoreleasepool {
    int self_test = (argc == 2 && strcmp(argv[1], "--stage-nonce-test") == 0);
    if (!self_test && argc < 7) {
      fprintf(stderr, "usage: %s MIL WEIGHT_BIN OUT_DIR WARMUP REPEAT in:FILE:BYTES... out:NAME:BYTES...\n", argv[0]);
      return 2;
    }
    if (!dlopen("/System/Library/PrivateFrameworks/AppleNeuralEngine.framework/AppleNeuralEngine", RTLD_NOW)) return 3;
    if (self_test) return stage_nonce_test();
    NSData *mil = [NSData dataWithContentsOfFile:@(argv[1])];
    NSData *weights = [NSData dataWithContentsOfFile:@(argv[2]) options:NSDataReadingMappedIfSafe error:nil];
    NSString *outDir = @(argv[3]);
    int warmup = atoi(argv[4]), repeat = atoi(argv[5]);
    if (!mil || !weights) { fprintf(stderr, "cannot read MIL or weights\n"); return 4; }

    NSMutableArray *ins = [NSMutableArray array], *inIdx = [NSMutableArray array];
    NSMutableArray *outs = [NSMutableArray array], *outIdx = [NSMutableArray array], *outNames = [NSMutableArray array];
    NSMutableArray *outSurfaces = [NSMutableArray array];
    Class surfaceObject = NSClassFromString(@"_ANEIOSurfaceObject");
    for (int i = 6; i < argc; i++) {
      NSArray *f = [@(argv[i]) componentsSeparatedByString:@":"];
      size_t bytes = (size_t)[f[2] longLongValue];
      IOSurfaceRef s = surface(bytes);
      if (!s) { fprintf(stderr, "IOSurfaceCreate %zu failed\n", bytes); return 5; }
      IOSurfaceLock(s, 0, NULL);
      memset(IOSurfaceGetBaseAddress(s), 0, bytes);
      if ([f[0] isEqualToString:@"in"]) {
        NSData *d = [NSData dataWithContentsOfFile:f[1]];
        if (!d || d.length > bytes) { fprintf(stderr, "input %s missing or larger than its surface\n", argv[i]); return 6; }
        memcpy(IOSurfaceGetBaseAddress(s), d.bytes, d.length);
      }
      IOSurfaceUnlock(s, 0, NULL);
      id wrapped = ((id (*)(id, SEL, IOSurfaceRef))objc_msgSend)(surfaceObject, @selector(objectWithIOSurface:), s);
      if ([f[0] isEqualToString:@"in"]) { [inIdx addObject:@(ins.count)]; [ins addObject:wrapped]; }
      else {
        [outIdx addObject:@(outs.count)]; [outs addObject:wrapped]; [outNames addObject:f[1]];
        [outSurfaces addObject:(__bridge id)s];
      }
    }

    NSDictionary *weightMap = @{@"@model_path/weights/weight.bin": @{@"offset": @0, @"data": weights}};
    // aned resolves the staged model at $TMPDIR/<hexStringIdentifier> and the
    // ident hashes only the descriptor inputs, so identical or same-structure
    // opens share one directory. A per-open nonce in optionsPlist makes the
    // ident (and thus the staging dir) unique; concurrent or repeated opens
    // can never collide with, overwrite, or read another model's staged files.
    NSData *optionsPlist = [NSPropertyListSerialization
        dataWithPropertyList:@{@"stage_nonce": NSUUID.UUID.UUIDString}
                      format:NSPropertyListBinaryFormat_v1_0 options:0 error:nil];
    id descriptor = ((id (*)(Class, SEL, id, id, id))objc_msgSend)(NSClassFromString(@"_ANEInMemoryModelDescriptor"),
        @selector(modelWithMILText:weights:optionsPlist:), mil, weightMap, optionsPlist);
    id model = ((id (*)(Class, SEL, id))objc_msgSend)(NSClassFromString(@"_ANEInMemoryModel"),
        @selector(inMemoryModelWithDescriptor:), descriptor);
    NSString *ident = ((id (*)(id, SEL))objc_msgSend)(model, @selector(hexStringIdentifier));
    if (!model || ident.length == 0) { fprintf(stderr, "in-memory model creation failed\n"); return 7; }
    NSString *staging = [NSTemporaryDirectory() stringByAppendingPathComponent:ident];
    NSFileManager *fm = NSFileManager.defaultManager;
    [fm createDirectoryAtPath:[staging stringByAppendingPathComponent:@"weights"] withIntermediateDirectories:YES
                   attributes:nil error:nil];
    [mil writeToFile:[staging stringByAppendingPathComponent:@"model.mil"] atomically:YES];
    [weights writeToFile:[staging stringByAppendingPathComponent:@"weights/weight.bin"] atomically:YES];

    NSError *error = nil;
    int rc = 0;
    CFAbsoluteTime t = CFAbsoluteTimeGetCurrent();
    BOOL ok = ((BOOL (*)(id, SEL, unsigned int, id, NSError **))objc_msgSend)(model,
        @selector(compileWithQoS:options:error:), 21, @{}, &error);
    double compileMs = ms_since(t);
    double loadMs = 0;
    NSMutableArray *times = [NSMutableArray array];
    if (!ok) { fprintf(stderr, "compile: %s\n", error.description.UTF8String); rc = 8; goto done; }
    t = CFAbsoluteTimeGetCurrent();
    ok = ((BOOL (*)(id, SEL, unsigned int, id, NSError **))objc_msgSend)(model, @selector(loadWithQoS:options:error:),
        21, @{}, &error);
    loadMs = ms_since(t);
    if (!ok) { fprintf(stderr, "load: %s\n", error.description.UTF8String); rc = 9; goto done; }
    {
      id request = ((id (*)(Class, SEL, id, id, id, id, id, id, id))objc_msgSend)(NSClassFromString(@"_ANERequest"),
          @selector(requestWithInputs:inputIndices:outputs:outputIndices:weightsBuffer:perfStats:procedureIndex:),
          ins, inIdx, outs, outIdx, nil, nil, @0);
      for (int i = 0; i < warmup + repeat; i++) {
        t = CFAbsoluteTimeGetCurrent();
        ok = ((BOOL (*)(id, SEL, unsigned int, id, id, NSError **))objc_msgSend)(model,
            @selector(evaluateWithQoS:options:request:error:), 21, @{}, request, &error);
        double ms = ms_since(t);
        if (!ok) { fprintf(stderr, "evaluate %d: %s\n", i, error.description.UTF8String); rc = 10; break; }
        if (i >= warmup) [times addObject:@(ms)];
      }
    }
    for (NSUInteger i = 0; rc == 0 && i < outSurfaces.count; i++) {
      IOSurfaceRef s = (__bridge IOSurfaceRef)outSurfaces[i];
      IOSurfaceLock(s, kIOSurfaceLockReadOnly, NULL);
      NSData *d = [NSData dataWithBytes:IOSurfaceGetBaseAddress(s) length:IOSurfaceGetAllocSize(s)];
      IOSurfaceUnlock(s, kIOSurfaceLockReadOnly, NULL);
      [d writeToFile:[outDir stringByAppendingPathComponent:[outNames[i] stringByAppendingString:@".bin"]] atomically:YES];
    }
    ((BOOL (*)(id, SEL, unsigned int, NSError **))objc_msgSend)(model, @selector(unloadWithQoS:error:), 21, nil);
  done:
    [fm removeItemAtPath:staging error:nil];
    NSData *json = [NSJSONSerialization dataWithJSONObject:@{@"rc": @(rc), @"identifier": ident,
        @"compile_ms": @(compileMs), @"load_ms": @(loadMs), @"exec_ms": times} options:0 error:nil];
    printf("%s\n", [[NSString alloc] initWithData:json encoding:NSUTF8StringEncoding].UTF8String);
    return rc;
  }
}
