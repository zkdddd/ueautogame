// Copyright Epic Games, Inc. All Rights Reserved.

#include "LoadSpawner.h"
#include "LoadActor.h"
#include "Engine/StaticMesh.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/World.h"
#include "UObject/ConstructorHelpers.h"

ALoadSpawner::ALoadSpawner()
{
	PrimaryActorTick.bCanEverTick = false;

	// 默认用引擎自带 Cube，免去手动指定资源
	static ConstructorHelpers::FObjectFinder<UStaticMesh> CubeMesh(TEXT("/Engine/BasicShapes/Cube.Cube"));
	if (CubeMesh.Succeeded())
	{
		Mesh = CubeMesh.Object;
	}
}

void ALoadSpawner::BeginPlay()
{
	Super::BeginPlay();

	if (!Mesh || InstanceCount <= 0)
	{
		UE_LOG(LogTemp, Warning, TEXT("LoadSpawner: Mesh 未设置或 InstanceCount 为 0，未生成任何负载"));
		return;
	}

	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	const FVector Origin = GetActorLocation();
	const int32 ColCount = FMath::Max(Columns, 1);

	FActorSpawnParameters SpawnParams;
	SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	SpawnParams.Owner = this;

	int32 SpawnedCount = 0;

	for (int32 Index = 0; Index < InstanceCount; ++Index)
	{
		const int32 Row = Index / ColCount;
		const int32 Col = Index % ColCount;

		const FVector SpawnLocation = Origin + FVector(Col * Spacing, Row * Spacing, 0.f);

		ALoadActor* SpawnedActor = World->SpawnActor<ALoadActor>(
			ALoadActor::StaticClass(), SpawnLocation, FRotator::ZeroRotator, SpawnParams);

		if (!SpawnedActor)
		{
			continue;
		}

		SpawnedActor->WorkIterations = WorkIterations;
		SpawnedActor->bAnimate = bAnimate;
		SpawnedActor->RotationSpeed = RotationSpeed;

		if (SpawnedActor->MeshComp)
		{
			SpawnedActor->MeshComp->SetStaticMesh(Mesh);
			SpawnedActor->MeshComp->SetCollisionEnabled(bEnableCollision ? ECollisionEnabled::QueryAndPhysics : ECollisionEnabled::NoCollision);
		}

		SpawnedActor->SetActorScale3D(SpawnScale);
		++SpawnedCount;
	}

	UE_LOG(LogTemp, Log, TEXT("LoadSpawner: 已生成 %d / %d 个 LoadActor，每个每帧迭代 %d 次，Animate=%d"),
		SpawnedCount, InstanceCount, WorkIterations, bAnimate ? 1 : 0);
}
