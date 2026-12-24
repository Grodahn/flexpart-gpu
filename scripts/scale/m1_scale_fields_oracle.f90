program m1_scale_fields_oracle
  ! Observe the unchanged original reader and metre-coordinate transform for #466.
  !
  ! Usage: m1_scale_fields_oracle <reader directory> <output directory> <nx> <ny> <member>...
  ! For every member it writes two streams of binary32 values, x fastest and northward:
  !   <member>.native.f32    fields as readwind_ecmwf leaves them, levels from the ground up
  !   <member>.prepared.f32  heights, then uu, vv and ww after verttransform_ecmwf
  ! The first member sets the heights, as the first analysis of an original run does.
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, &
    loutrestart, lcw, numthreads
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, height, uu, vv, ww, ps, oro, tt2, td2, u10, v10, tth, qvh
  use verttransform_mod, only: verttransform_ecmwf
  implicit none
  integer, parameter :: fixed_arguments=4, levels=138, slot=1
  character(len=1024) :: input_dir, output_dir, word
  integer :: nx_grid, ny_grid, members, member, stream
  real, allocatable :: native_u(:,:,:), native_v(:,:,:), native_w(:,:,:), pv(:,:,:)

  members=command_argument_count()-fixed_arguments
  if (members<1 .or. numpf/=1) error stop 'invalid oracle arguments'
  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_dir)
  call get_command_argument(3, word); read(word,*) nx_grid
  call get_command_argument(4, word); read(word,*) ny_grid
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.; numthreads=1
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(members))
  do member=1,members
    call get_command_argument(fixed_arguments+member, word)
    wfname(member)=trim(word)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=nx_grid .or. ny/=ny_grid .or. nxmax/=nx_grid .or. nymax/=ny_grid .or. &
      nuvz/=levels .or. nwz/=levels .or. nz/=levels .or. lprecint) error stop 'unexpected ERA5 reader layout'
  allocate(native_u(0:nxmax-1,0:nymax-1,nuvzmax), native_v(0:nxmax-1,0:nymax-1,nuvzmax), &
    native_w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax))
  ! PV is an unrelated output of the transform. No consumer here uses it.
  pv=0.
  do member=1,members
    call get_command_argument(fixed_arguments+member, word)
    call readwind_ecmwf(member,slot,native_u,native_v,native_w)
    open(newunit=stream,file=trim(output_dir)//'/'//trim(word)//'.native.f32',status='new', &
      access='stream',form='unformatted',action='write')
    write(stream) ps(:,:,1,slot),oro,tt2(:,:,1,slot),td2(:,:,1,slot),u10(:,:,1,slot),v10(:,:,1,slot), &
      tth(:,:,2:levels,slot),qvh(:,:,2:levels,slot),native_u(:,:,2:levels),native_v(:,:,2:levels), &
      native_w(:,:,1:levels)
    close(stream)
    call verttransform_ecmwf(slot,native_u,native_v,native_w,pv)
    open(newunit=stream,file=trim(output_dir)//'/'//trim(word)//'.prepared.f32',status='new', &
      access='stream',form='unformatted',action='write')
    write(stream) height(1:levels),uu(:,:,1:levels,slot),vv(:,:,1:levels,slot),ww(:,:,1:levels,slot)
    close(stream)
  enddo
end program
